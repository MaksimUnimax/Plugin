// A process serves exactly one computation. Only framed JSON crosses its boundary.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"os"
	"time"

	sj "go.starlark.net/lib/json"
	"go.starlark.net/starlark"
	"go.starlark.net/syntax"
)

const (
	inputLimit    = 128 << 10
	resultLimit   = 16 << 10
	responseLimit = (2 << 20) + 1024
	maxSteps      = 200000
	maxCalls      = 32
)

type begin struct {
	Version int             `json:"version"`
	Program string          `json:"program"`
	Data    json.RawMessage `json:"data"`
}

type reply struct {
	ID    int             `json:"id"`
	Value json.RawMessage `json:"value"`
}

type packet struct {
	ID      int             `json:"id,omitempty"`
	Invoke  string          `json:"invoke,omitempty"`
	Params  json.RawMessage `json:"params,omitempty"`
	Done    json.RawMessage `json:"done,omitempty"`
	Failure string          `json:"failure,omitempty"`
}

type machine struct {
	input  *bufio.Scanner
	output *json.Encoder
	thread starlark.Thread
	count  int
	left   time.Duration
	since  time.Time
	budget *time.Timer
}

func (m *machine) startClock() {
	m.since = time.Now()
	m.budget = time.AfterFunc(m.left, func() { m.thread.Cancel("time_limit") })
}

func (m *machine) jsonCall(name string, value starlark.Value) (starlark.Value, error) {
	return starlark.Call(&m.thread, sj.Module.Members[name], starlark.Tuple{value}, nil)
}

func (m *machine) decode(data json.RawMessage) (starlark.Value, error) {
	v, err := m.jsonCall("decode", starlark.String(data))
	if err == nil {
		v.Freeze()
	}
	return v, err
}

func (m *machine) encode(v starlark.Value, limit int) (json.RawMessage, error) {
	x, err := m.jsonCall("encode", v)
	if err != nil {
		return nil, err
	}
	s, ok := starlark.AsString(x)
	if !ok || len(s) > limit {
		return nil, errors.New("output_limit")
	}
	return json.RawMessage(s), nil
}

func (m *machine) invoke(_ *starlark.Thread, fn *starlark.Builtin, args starlark.Tuple, kw []starlark.Tuple) (starlark.Value, error) {
	if len(kw) != 0 || m.count >= maxCalls {
		return nil, errors.New("call_limit")
	}
	raw, err := m.encode(starlark.NewList([]starlark.Value(args)), inputLimit)
	if err != nil {
		return nil, err
	}
	if !m.budget.Stop() {
		return nil, errors.New("time_limit")
	}
	m.left -= time.Since(m.since)
	if m.left <= 0 {
		return nil, errors.New("time_limit")
	}
	m.count++
	if m.output.Encode(packet{ID: m.count, Invoke: fn.Name(), Params: raw}) != nil || !m.input.Scan() {
		return nil, errors.New("broker_closed")
	}
	m.startClock()
	var r reply
	if json.Unmarshal(m.input.Bytes(), &r) != nil || r.ID != m.count || r.Value == nil {
		return nil, errors.New("invalid_response")
	}
	return m.decode(r.Value)
}

func (m *machine) compute() packet {
	if os.Geteuid() == 0 {
		return packet{Failure: "unprivileged_process_required"}
	}
	var b begin
	if !m.input.Scan() || len(m.input.Bytes()) > inputLimit ||
		json.Unmarshal(m.input.Bytes(), &b) != nil || b.Version != 3 || len(b.Program) < 1 || len(b.Program) > 16<<10 {
		return packet{Failure: "bad_input"}
	}
	m.thread.Name = "customer"
	m.thread.Print = func(*starlark.Thread, string) {}
	m.thread.SetMaxExecutionSteps(maxSteps)
	m.left = 2 * time.Second
	m.startClock()
	defer func() { m.budget.Stop() }()
	data, err := m.decode(b.Data)
	if _, ok := data.(*starlark.Dict); err != nil || !ok {
		return packet{Failure: "bad_input"}
	}

	env := starlark.StringDict{"data": data, "json": sj.Module}
	for _, op := range []string{"connections", "market_request", "file_list", "file_read", "file_get", "file_save"} {
		env[op] = starlark.NewBuiltin(op, m.invoke)
	}
	vars, err := starlark.ExecFileOptions(&syntax.FileOptions{}, &m.thread, "user.star", b.Program, env)
	if err != nil {
		switch {
		case m.thread.ExecutionSteps() >= maxSteps:
			return packet{Failure: "step_limit"}
		case time.Since(m.since) >= m.left:
			return packet{Failure: "time_limit"}
		case m.count >= maxCalls:
			return packet{Failure: "call_limit"}
		default:
			return packet{Failure: "rejected"}
		}
	}
	result, ok := vars["result"].(*starlark.Dict)
	if !ok {
		return packet{Failure: "result_object_required"}
	}
	value, err := m.encode(result, resultLimit)
	if err != nil {
		if err.Error() == "output_limit" {
			return packet{Failure: "output_limit"}
		}
		return packet{Failure: "result_not_json"}
	}
	return packet{Done: value}
}

func main() {
	deadline := time.AfterFunc(90*time.Second, func() { os.Exit(1) })
	defer deadline.Stop()
	scanner := bufio.NewScanner(os.Stdin)
	scanner.Buffer(make([]byte, 8192), responseLimit)
	m := machine{input: scanner, output: json.NewEncoder(os.Stdout)}
	m.output.SetEscapeHTML(false)
	if m.output.Encode(m.compute()) != nil {
		os.Exit(1)
	}
}
