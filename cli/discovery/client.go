package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/cookiejar"
	"net/url"
	"strings"
	"time"
)

type project struct {
	ID   int64  `json:"id"`
	Key  string `json:"key"`
	Name string `json:"name"`
}

type message struct {
	Sequence int64  `json:"sequence"`
	Role     string `json:"role"`
	Content  string `json:"content"`
}

type turn struct {
	ID     int64  `json:"id"`
	Status string `json:"status"`
	Error  string `json:"error"`
}

type proposal struct {
	ID              string     `json:"id"`
	Title           string     `json:"title"`
	Goal            string     `json:"megaprompt"`
	DependsOn       []string   `json:"depends_on"`
	Draft           *planDraft `json:"plan_draft"`
	DraftSource     string     `json:"draft_source"`
	PlanningError   string     `json:"planning_error"`
	ValidationError string     `json:"validation_error"`
	CreatedTask     string     `json:"created_task_id"`
}

type planDelivery struct {
	Summary     string   `json:"summary"`
	Evidence    []string `json:"evidence"`
	Outputs     []string `json:"outputs"`
	Commands    []string `json:"commands"`
	Integration []string `json:"integration_commands"`
	Artifacts   []struct {
		Path  string `json:"path"`
		Label string `json:"label"`
	} `json:"artifacts"`
}

type planDraft struct {
	Brief    string `json:"brief_markdown"`
	Plan     string `json:"plan_markdown"`
	Metadata struct {
		Delivery planDelivery `json:"delivery"`
		Checks   []string     `json:"validation_commands"`
		Children []struct {
			Title       string       `json:"title"`
			Objective   string       `json:"objective"`
			Interfaces  []string     `json:"interfaces"`
			Constraints []string     `json:"constraints"`
			Acceptance  []string     `json:"done_when"`
			Delivery    planDelivery `json:"delivery"`
		} `json:"implementation_tasks"`
	} `json:"metadata"`
}

type discovery struct {
	ID           int64             `json:"id"`
	ProjectID    int64             `json:"project_id"`
	Title        string            `json:"title"`
	Status       string            `json:"status"`
	Messages     []message         `json:"messages"`
	Turn         *turn             `json:"current_turn"`
	ReviewTokens map[string]string `json:"review_tokens"`
	State        struct {
		Proposals []proposal `json:"task_proposals"`
	} `json:"state"`
}

func (d discovery) busy() bool {
	return d.Turn != nil && (d.Turn.Status == "RUNNING" || d.Turn.Status == "QUEUED")
}

func (d discovery) ready(p proposal) bool {
	return d.Status == "OPEN" && !d.busy() && p.CreatedTask == "" && p.Draft != nil &&
		p.DraftSource != "" && p.PlanningError == "" && p.ValidationError == "" && d.ReviewTokens[p.ID] != ""
}

type createdTask struct {
	ID    string `json:"id"`
	Title string `json:"title"`
}

type apiError struct {
	Status int
	Detail string
}

func (e *apiError) Error() string {
	return fmt.Sprintf("Carlo HTTP %d: %s", e.Status, e.Detail)
}

type client struct {
	base   string
	origin string
	http   *http.Client
}

func newClient(server string) (*client, error) {
	address, err := url.Parse(server)
	if err != nil || address.Hostname() == "" || (address.Scheme != "https" && address.Scheme != "http") ||
		address.User != nil || address.RawQuery != "" || address.Fragment != "" {
		return nil, errors.New("--server richiede un URL http:// o https:// di Carlo")
	}
	jar, err := cookiejar.New(nil)
	if err != nil {
		return nil, err
	}
	return &client{
		base:   strings.TrimRight(address.String(), "/"),
		origin: address.Scheme + "://" + address.Host,
		http: &http.Client{
			Jar:     jar,
			Timeout: 15 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}, nil
}

func (c *client) request(ctx context.Context, method, path string, body, result any) error {
	var input io.Reader
	if body != nil {
		payload, err := json.Marshal(body)
		if err != nil {
			return err
		}
		input = bytes.NewReader(payload)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.base+path, input)
	if err != nil {
		return err
	}
	if method == http.MethodPost {
		req.Header.Set("Origin", c.origin)
		req.Header.Set("Content-Type", "application/json")
	}
	res, err := c.http.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	decoder := json.NewDecoder(io.LimitReader(res.Body, 32<<20))
	if res.StatusCode < 200 || res.StatusCode >= 300 {
		failure := apiError{Status: res.StatusCode, Detail: http.StatusText(res.StatusCode)}
		var response struct {
			Detail string `json:"detail"`
		}
		if decoder.Decode(&response) == nil && response.Detail != "" {
			failure.Detail = response.Detail
		}
		return &failure
	}
	if result == nil {
		_, err = io.Copy(io.Discard, io.LimitReader(res.Body, 1<<20))
		return err
	}
	return decoder.Decode(result)
}

func discoveryPath(id int64) string {
	return fmt.Sprintf("/api/discoveries/%d", id)
}
