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

	tea "github.com/charmbracelet/bubbletea"
)

func TestTerminalOpensPlanAndRequiresApprovalOfCurrentVersion(t *testing.T) {
	var version, attempts, accepted atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/discoveries/42":
			current := version.Load()
			if current == 0 {
				fmt.Fprint(w, `{"id":42,"title":"Initial text","status":"OPEN","current_turn":{"status":"RUNNING"}}`)
				return
			}
			fmt.Fprintf(w, `{"id":42,"title":"Filter photos by year","status":"OPEN",
				"state":{"task_proposals":[{"id":"photos","title":"Year filter","draft_source":"ready",
				"plan_draft":{"brief_markdown":"Brief %d","plan_markdown":"Filter plan %d"}}]},
				"review_tokens":{"photos":"v%d"}}`, current, current, current)
		case "/api/discoveries/42/tasks":
			attempts.Add(1)
			var request approval
			if err := json.NewDecoder(r.Body).Decode(&request); err != nil {
				t.Error(err)
			}
			if len(request.IDs) != 1 || request.IDs[0] != "photos" {
				t.Errorf("unexpected approval: %v", request)
			}
			if request.Tokens["photos"] != fmt.Sprintf("v%d", version.Load()) {
				w.WriteHeader(http.StatusConflict)
				fmt.Fprint(w, `{"detail":"proposal changed since review"}`)
				return
			}
			if !request.DeployTest {
				t.Error("explicit test deployment was lost")
			}
			accepted.Add(1)
			fmt.Fprint(w, `[{"id":"PHOTO-1","title":"Year filter"}]`)
		default:
			t.Error(r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	api, err := newClient(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	log := &bytes.Buffer{}
	chat := &chat{ctx: context.Background(), api: api, out: log}
	if err := chat.open(42); err != nil {
		t.Fatal(err)
	}
	ui := newTerminalUI(chat, log, nil)
	ui.Update(tea.WindowSizeMsg{Width: 100, Height: 25})
	if ui.review != nil {
		t.Fatal("opened review while planning")
	}
	version.Store(1)
	completed := event{Type: "discovery.turn.completed", DiscoveryID: 42}
	ui.Update(completed)
	if ui.review == nil || !strings.Contains(ui.View(), "Brief 1") {
		t.Fatal("did not open the completed plan")
	}
	key := func(key tea.KeyType) { ui.Update(tea.KeyMsg{Type: key}) }
	key(tea.KeyEnter)
	key(tea.KeyEsc)
	ui.Update(completed)
	if ui.review != nil || !strings.Contains(ui.View(), "Piano pronto") || attempts.Load() != 0 {
		t.Fatal("did not return to chat without posting an approval")
	}
	key(tea.KeyTab)
	key(tea.KeyEnter)
	key(tea.KeySpace)
	key(tea.KeyTab)
	version.Store(2)
	key(tea.KeyEnter)
	if ui.review == nil || !strings.Contains(ui.View(), "Brief 2") || attempts.Load() != 1 || accepted.Load() != 0 {
		t.Fatal("did not require a new review after the plan changed")
	}
	if ui.review.deployTest {
		t.Fatal("deployment preselected")
	}
	key(tea.KeyCtrlT)
	key(tea.KeySpace)
	key(tea.KeyTab)
	key(tea.KeyEnter)
	if accepted.Load() != 1 || ui.review != nil || !strings.Contains(log.String(), "PHOTO-1") {
		t.Fatal("did not queue the explicitly approved plan")
	}
}
