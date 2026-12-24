package main

import (
	"context"
	"fmt"
	"net/http"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

type event struct {
	Sequence    int64  `json:"sequence"`
	DiscoveryID int64  `json:"discovery_id"`
	Type        string `json:"type"`
	Payload     struct {
		Delta  string `json:"delta"`
		TurnID int64  `json:"turn_id"`
	} `json:"payload"`
}

func (c *client) socket(ctx context.Context, query string) (*websocket.Conn, error) {
	timeout, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	socket, response, err := websocket.Dial(timeout, c.base+"/api/ws"+query, &websocket.DialOptions{
		HTTPClient: c.http,
		HTTPHeader: http.Header{"Origin": []string{c.origin}},
	})
	if err != nil {
		if response != nil && (response.StatusCode == http.StatusUnauthorized || response.StatusCode == http.StatusForbidden) {
			return nil, &apiError{Status: response.StatusCode, Detail: "sessione scaduta o accesso negato"}
		}
		return nil, err
	}
	socket.SetReadLimit(8 << 20)
	return socket, nil
}

func (c *client) stream(ctx context.Context) (<-chan event, error) {
	socket, err := c.socket(ctx, "")
	if err != nil {
		return nil, err
	}
	var ready event
	timeout, cancel := context.WithTimeout(ctx, 10*time.Second)
	err = wsjson.Read(timeout, socket, &ready)
	cancel()
	if err != nil || ready.Type != "connection.ready" {
		socket.CloseNow()
		return nil, fmt.Errorf("Carlo non ha inizializzato il flusso eventi")
	}

	events := make(chan event, 32)
	go func() {
		defer close(events)
		cursor := ready.Sequence
		for {
			var current event
			err := wsjson.Read(ctx, socket, &current)
			if err == nil {
				if current.Sequence > cursor {
					cursor = current.Sequence
				}
				if current.DiscoveryID != 0 && !sendEvent(ctx, events, current) {
					socket.CloseNow()
					return
				}
				continue
			}
			socket.CloseNow()
			if !sendEvent(ctx, events, event{Type: "client.disconnected"}) {
				return
			}

			for {
				select {
				case <-ctx.Done():
					return
				case <-time.After(time.Second):
				}
				var connectError error
				socket, connectError = c.socket(ctx, fmt.Sprintf("?after=%d", cursor))
				if connectError == nil {
					if !sendEvent(ctx, events, event{Type: "client.reconnected"}) {
						socket.CloseNow()
						return
					}
					break
				}
				if _, ok := connectError.(*apiError); ok {
					_ = sendEvent(ctx, events, event{Type: "client.unauthorized"})
					return
				}
			}
		}
	}()
	return events, nil
}

func sendEvent(ctx context.Context, events chan<- event, entry event) bool {
	select {
	case events <- entry:
		return true
	case <-ctx.Done():
		return false
	}
}
