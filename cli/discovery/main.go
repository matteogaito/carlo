package main

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"golang.org/x/term"
)

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt)
	defer cancel()
	if err := run(ctx); err != nil && !errors.Is(err, context.Canceled) {
		fmt.Fprintln(os.Stderr, "carlo-discovery:", terminalText(err.Error()))
		os.Exit(1)
	}
}

func run(ctx context.Context) error {
	server := flag.String("server", "", "URL del server Carlo")
	projectKey := flag.String("project", "", "filtra le Discovery per chiave progetto")
	resume := flag.Int64("resume", 0, "ID della Discovery da riprendere")
	user := flag.String("user", "", "nome utente Carlo")
	flag.Parse()
	if *resume < 0 || flag.NArg() != 0 {
		return errors.New("usa --help per le opzioni del comando")
	}
	api, err := newClient(*server)
	if err != nil {
		return err
	}
	fd := int(os.Stdin.Fd())
	if !term.IsTerminal(fd) {
		return errors.New("avvia carlo-discovery in un terminale interattivo")
	}
	input := bufio.NewScanner(os.Stdin)
	input.Buffer(make([]byte, 4096), 4<<20)
	if *user == "" {
		fmt.Print("Utente Carlo: ")
		if !input.Scan() {
			return input.Err()
		}
		*user = strings.TrimSpace(input.Text())
	}
	fmt.Print("Password Carlo: ")
	password, err := term.ReadPassword(fd)
	fmt.Println()
	if err != nil {
		return err
	}
	err = api.request(ctx, http.MethodPost, "/api/auth/login", map[string]string{"username": *user, "password": string(password)}, nil)
	clear(password)
	if err != nil {
		return err
	}
	defer func() {
		logout, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		_ = api.request(logout, http.MethodPost, "/api/auth/logout", nil, nil)
	}()

	output := &bytes.Buffer{}
	chat := chat{ctx: ctx, api: api, out: output}
	if err := api.request(ctx, http.MethodGet, "/api/projects", nil, &chat.projects); err != nil {
		return err
	}
	if *projectKey != "" {
		chat.filter, err = chat.getProject(*projectKey)
		if err != nil {
			return err
		}
		chat.target = chat.filter
	}

	streamContext, stopStream := context.WithCancel(ctx)
	defer stopStream()
	events, err := api.stream(streamContext)
	if err != nil {
		return err
	}
	chat.say("Carlo Discovery · /help per i comandi\n")
	if *resume > 0 {
		err = chat.open(*resume)
	} else {
		err = chat.list(false)
	}
	if err != nil {
		return err
	}

	ui := newTerminalUI(&chat, output, events)
	_, err = tea.NewProgram(ui, tea.WithContext(ctx), tea.WithAltScreen()).Run()
	if ctx.Err() != nil {
		return ctx.Err()
	}
	if err != nil {
		return err
	}
	return ui.err
}
