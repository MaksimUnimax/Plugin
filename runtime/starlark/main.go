// Command starlark-runner executes a calculation inside the Stage sandbox.
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"time"

	starlarkjson "go.starlark.net/lib/json"
	"go.starlark.net/starlark"
	"go.starlark.net/syntax"
)

const (
	inputLimit  = 128 * 1024
	sourceLimit = 16 * 1024
	outputLimit = 16 * 1024
	maxSteps    = 200_000
)

type request struct {
	Source string          `json:"source"`
	Input  json.RawMessage `json:"input"`
}

type response struct {
	Result json.RawMessage `json:"result,omitempty"`
	Error  string          `json:"error,omitempty"`
}

func main() {
	var reply response
	if os.Geteuid() == 0 {
		reply.Error = "unprivileged_process_required"
	} else {
		body, err := io.ReadAll(io.LimitReader(os.Stdin, inputLimit+1))
		if err != nil || len(body) > inputLimit {
			reply.Error = "input_limit"
		} else {
			reply = evaluate(body)
		}
	}
	if err := json.NewEncoder(os.Stdout).Encode(reply); err != nil {
		os.Exit(1)
	}
	if reply.Error != "" {
		os.Exit(1)
	}
}

func evaluate(body []byte) response {
	var req request
	decoder := json.NewDecoder(bytes.NewReader(body))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&req); err != nil || decoder.Decode(new(any)) != io.EOF ||
		len(req.Source) == 0 || len(req.Source) > sourceLimit {
		return response{Error: "invalid_request"}
	}

	thread := &starlark.Thread{
		Name:  "calculation",
		Print: func(_ *starlark.Thread, _ string) {},
		Load: func(_ *starlark.Thread, _ string) (starlark.StringDict, error) {
			return nil, errors.New("modules are disabled")
		},
	}
	thread.SetMaxExecutionSteps(maxSteps)
	timeout := time.AfterFunc(2*time.Second, func() { thread.Cancel("time limit") })
	defer timeout.Stop()

	input, err := starlark.Call(
		thread, starlarkjson.Module.Members["decode"], starlark.Tuple{starlark.String(req.Input)}, nil,
	)
	if err != nil {
		return response{Error: "invalid_input"}
	}
	if _, ok := input.(*starlark.Dict); !ok {
		return response{Error: "invalid_input"}
	}
	input.Freeze()
	program, err := starlark.ExecFileOptions(
		&syntax.FileOptions{}, thread, "calculation.star", req.Source,
		starlark.StringDict{"data": input},
	)
	if err != nil {
		if thread.ExecutionSteps() >= maxSteps {
			return response{Error: "step_limit"}
		}
		return response{Error: "execution_rejected"}
	}
	result, ok := program["result"].(*starlark.Dict)
	if !ok {
		return response{Error: "result_object_required"}
	}
	encoded, err := starlark.Call(
		thread, starlarkjson.Module.Members["encode"], starlark.Tuple{result}, nil,
	)
	if err != nil {
		return response{Error: "result_not_json"}
	}
	output, ok := starlark.AsString(encoded)
	if !ok || len(output) > outputLimit {
		return response{Error: "output_limit"}
	}
	return response{Result: json.RawMessage(output)}
}
