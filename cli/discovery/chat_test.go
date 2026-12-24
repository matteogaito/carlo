package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

func TestRecoverReviewAndQueueDiscovery(t *testing.T) {
	var queued atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/auth/login" {
			http.SetCookie(w, &http.Cookie{Name: "carlo_session", Value: "test-session", Path: "/", HttpOnly: true})
			w.WriteHeader(200)
			return
		}
		if cookie, err := r.Cookie("carlo_session"); err != nil || cookie.Value != "test-session" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		switch r.URL.Path {
		case "/api/discoveries":
			fmt.Fprint(w, `[{"id":42,"project_id":3,"status":"OPEN","title":"Saved chat"}]`)
		case "/api/discoveries/42":
			fmt.Fprint(w, `{"id":42,"project_id":3,"status":"OPEN","title":"Saved chat",
				"messages":[{"sequence":1,"role":"user","content":"Original question"},
				            {"sequence":2,"role":"assistant","content":"Saved answer"}],
				"state":{"task_proposals":[{"id":"deliver","title":"Deliver client","draft_source":"source",
					"plan_draft":{"brief_markdown":"Brief","plan_markdown":"Plan to review"}}]},
				"review_tokens":{"deliver":"reviewed-version"}}`)
		case "/api/discoveries/42/tasks":
			if r.Header.Get("Origin") != "http://"+r.Host {
				t.Error("queue request did not send the Carlo origin")
			}
			var received approval
			if err := json.NewDecoder(r.Body).Decode(&received); err != nil || len(received.IDs) != 1 ||
				received.IDs[0] != "deliver" || received.Tokens["deliver"] != "reviewed-version" {
				t.Error("queue request did not include the reviewed proposal", received)
			}
			queued.Add(1)
			fmt.Fprint(w, `[{"id":"APP-1","title":"Deliver client"}]`)
		default:
			t.Error("unexpected request", r.URL)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()

	api, err := newClient(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	if err := api.request(ctx, http.MethodPost, "/api/auth/login", map[string]string{"username": "admin"}, nil); err != nil {
		t.Fatal(err)
	}
	var output bytes.Buffer
	chat := chat{ctx: ctx, api: api, out: &output, projects: []project{{ID: 3, Key: "APP"}}}
	for _, command := range []string{"/list", "/open 42", "/queue deliver", "no", "/queue deliver"} {
		if _, err := chat.command(command); err != nil {
			t.Fatal(err)
		}
	}
	for _, text := range []string{"Saved chat", "Original question", "Saved answer", "Plan to review"} {
		if !strings.Contains(output.String(), text) {
			t.Errorf("missing from terminal: %s", text)
		}
	}
	if queued.Load() != 0 {
		t.Fatal("sent a task without explicit approval")
	}
	if _, err := chat.command("sì"); err != nil {
		t.Fatal(err)
	}
	if queued.Load() != 1 || !strings.Contains(output.String(), "APP-1") {
		t.Fatal("approved task was not queued")
	}
}

func TestDiscoveryStreamResumesWithLastCursor(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		socket, err := websocket.Accept(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer socket.CloseNow()
		write := func(entry event) {
			if err := wsjson.Write(r.Context(), socket, entry); err != nil {
				t.Error(err)
			}
		}
		switch r.URL.Query().Get("after") {
		case "":
			write(event{Sequence: 98, Type: "connection.ready"})
			write(event{Sequence: 99, DiscoveryID: 42, Type: "discovery.message.delta"})
			_ = socket.Close(websocket.StatusGoingAway, "simulated reconnect")
		case "99":
			write(event{Sequence: 100, DiscoveryID: 42, Type: "discovery.turn.completed"})
			<-socket.CloseRead(r.Context()).Done()
		default:
			t.Error("incorrect stream cursor", r.URL)
		}
	}))
	defer server.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	defer cancel()
	api, err := newClient(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	stream, err := api.stream(ctx)
	if err != nil {
		t.Fatal(err)
	}
	for _, expected := range []string{"discovery.message.delta", "client.disconnected", "client.reconnected", "discovery.turn.completed"} {
		select {
		case e := <-stream:
			if e.Type != expected {
				t.Fatalf("got %q, want %q", e.Type, expected)
			}
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		}
	}
}
