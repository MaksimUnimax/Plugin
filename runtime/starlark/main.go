// A fresh unprivileged process handles one framed Sellrum calculation.
package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"time"

	sj "go.starlark.net/lib/json"
	"go.starlark.net/starlark"
	"go.starlark.net/syntax"
)

type session struct {
	reader    *bufio.Reader
	writer    *json.Encoder
	thread    *starlark.Thread
	timer     *time.Timer
	started   time.Time
	remaining time.Duration
	calls     int
}
type message map[string]any

func (s *session) frame(max int) ([]byte, error) {
	var b []byte
	for {
		part, err := s.reader.ReadSlice('\n')
		if len(b)+len(part) > max+1 {
			return nil, errors.New("frame_limit")
		}
		b = append(b, part...)
		if err == bufio.ErrBufferFull {
			continue
		}
		if err != nil {
			return nil, err
		}
		return bytes.TrimSpace(b), nil
	}
}

func (s *session) convert(fn string, v starlark.Value) (starlark.Value, error) {
	return starlark.Call(s.thread, sj.Module.Members[fn], starlark.Tuple{v}, nil)
}
func (s *session) resume() {
	s.started = time.Now()
	s.timer = time.AfterFunc(s.remaining, func() { s.thread.Cancel("compute limit") })
}
func (s *session) request(_ *starlark.Thread, f *starlark.Builtin, args starlark.Tuple, kw []starlark.Tuple) (starlark.Value, error) {
	s.calls++
	if len(kw) > 0 || s.calls > 32 {
		return nil, errors.New("bad call")
	}
	data, err := s.convert("encode", starlark.NewList([]starlark.Value(args)))
	if err != nil {
		return nil, err
	}
	a, ok := starlark.AsString(data)
	if !ok || len(a) > 128<<10 {
		return nil, errors.New("arguments")
	}
	if !s.timer.Stop() {
		return nil, errors.New("compute limit")
	}
	s.remaining -= time.Since(s.started)
	if s.remaining <= 0 {
		return nil, errors.New("compute limit")
	}
	if err = s.writer.Encode(message{"call": f.Name(), "args": json.RawMessage(a)}); err != nil {
		return nil, err
	}
	reply, err := s.frame(2 << 20)
	if err != nil {
		return nil, err
	}
	s.resume()
	v, err := s.convert("decode", starlark.String(reply))
	if err == nil {
		v.Freeze()
	}
	return v, err
}

func (s *session) execute() message {
	fail := func(code string) message { return message{"error": code} }
	if os.Geteuid() == 0 {
		return fail("unprivileged_process_required")
	}
	var req struct {
		Protocol int
		Source   string
		Input    json.RawMessage
	}
	line, err := s.frame(128 << 10)
	if err != nil || json.Unmarshal(line, &req) != nil || req.Protocol != 2 || len(req.Source) == 0 || len(req.Source) > 16<<10 {
		return fail("bad_input")
	}
	s.thread = &starlark.Thread{Name: "sellrum", Print: func(*starlark.Thread, string) {}}
	s.thread.SetMaxExecutionSteps(200000)
	s.remaining = 2 * time.Second
	s.resume()
	defer func() { s.timer.Stop() }()
	value, err := s.convert("decode", starlark.String(req.Input))
	if _, ok := value.(*starlark.Dict); err != nil || !ok {
		return fail("bad_input")
	}
	value.Freeze()
	env := starlark.StringDict{"data": value, "json": sj.Module}
	for _, name := range []string{"market", "file_read", "file_save"} {
		env[name] = starlark.NewBuiltin(name, s.request)
	}
	vars, err := starlark.ExecFileOptions(&syntax.FileOptions{}, s.thread, "workspace.star", req.Source, env)
	if err != nil {
		if s.thread.ExecutionSteps() >= 200000 {
			return fail("step_limit")
		}
		return fail("rejected")
	}
	result, ok := vars["result"].(*starlark.Dict)
	if !ok {
		return fail("result_object_required")
	}
	data, err := s.convert("encode", result)
	if err != nil {
		return fail("result_not_json")
	}
	answer, ok := starlark.AsString(data)
	if !ok || len(answer) > 16<<10 {
		return fail("output_limit")
	}
	return message{"result": json.RawMessage(answer)}
}

func main() {
	deadline := time.AfterFunc(90*time.Second, func() { os.Exit(1) })
	defer deadline.Stop()
	s := session{reader: bufio.NewReader(os.Stdin), writer: json.NewEncoder(os.Stdout)}
	if err := s.writer.Encode(s.execute()); err != nil {
		fmt.Fprintln(os.Stderr, "output unavailable")
		os.Exit(1)
	}
}
