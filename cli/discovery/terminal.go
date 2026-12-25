package main

import (
	"bytes"
	"errors"
	"fmt"
	"net/http"
	"strings"

	"github.com/charmbracelet/bubbles/textinput"
	"github.com/charmbracelet/bubbles/viewport"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"
)

type terminalUI struct {
	chat     *chat
	log      *bytes.Buffer
	events   <-chan event
	message  textinput.Model
	chatView viewport.Model
	planView viewport.Model
	review   *planReview
	seen     map[int64]map[string]string
	action   bool
	notice   string
	width    int
	logSize  int
	err      error
}

func newTerminalUI(chat *chat, log *bytes.Buffer, events <-chan event) *terminalUI {
	input := textinput.New()
	input.Placeholder = "Scrivi un messaggio"
	input.CharLimit = 4 << 20
	input.Focus()
	return &terminalUI{
		chat: chat, log: log, events: events, message: input, logSize: -1,
		seen:     map[int64]map[string]string{},
		chatView: viewport.New(0, 0), planView: viewport.New(0, 0),
	}
}

type closedEvents struct{}

func (m *terminalUI) readEvent() tea.Cmd {
	return func() tea.Msg {
		select {
		case entry, ok := <-m.events:
			if ok {
				return entry
			}
		case <-m.chat.ctx.Done():
		}
		return closedEvents{}
	}
}

func (m *terminalUI) Init() tea.Cmd {
	return tea.Batch(textinput.Blink, m.readEvent())
}

func (m *terminalUI) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width = max(1, msg.Width)
		m.message.Width = max(1, m.width-3)
		m.chatView.Width, m.planView.Width = m.width, m.width
		m.chatView.Height = max(1, msg.Height-5)
		m.planView.Height = max(1, msg.Height-7)
		m.updateLog(true)
		m.updatePlan()
		m.openPlan(true)
		return m, nil
	case closedEvents:
		m.err = errors.New("flusso eventi chiuso")
		return m, tea.Quit
	case event:
		if err := m.chat.handleEvent(msg); err != nil {
			if msg.Type == "client.unauthorized" {
				m.err = err
				return m, tea.Quit
			}
			m.chat.say("\n%s\n", err)
		}
		m.updateLog(false)
		m.openPlan(true)
		return m, m.readEvent()
	case tea.KeyMsg:
		if msg.Type == tea.KeyCtrlC {
			return m, tea.Quit
		}
		if m.review != nil {
			return m, m.reviewKey(msg)
		}
		return m, m.chatKey(msg)
	}
	var cmd tea.Cmd
	if m.review == nil {
		m.message, cmd = m.message.Update(msg)
	}
	return m, cmd
}

func (m *terminalUI) chatKey(key tea.KeyMsg) tea.Cmd {
	switch key.Type {
	case tea.KeyTab:
		if len(m.readyPlans()) > 0 && !m.action {
			m.action = true
			m.message.Blur()
			return nil
		}
		fallthrough
	case tea.KeyEsc:
		m.action = false
		return m.message.Focus()
	case tea.KeyEnter:
		if m.action {
			if err := m.chat.refresh(); err != nil {
				m.chat.say("\n%s\n", err)
			}
			m.updateLog(false)
			m.openPlan(false)
			return nil
		}
		if line := strings.TrimSpace(m.message.Value()); line != "" {
			m.message.Reset()
			quit, err := m.chat.command(line)
			if err != nil {
				m.chat.say("\n%s\n", err)
			}
			m.updateLog(true)
			m.openPlan(true)
			if quit {
				return tea.Quit
			}
		}
		return nil
	case tea.KeyPgUp, tea.KeyPgDown, tea.KeyUp, tea.KeyDown:
		var cmd tea.Cmd
		m.chatView, cmd = m.chatView.Update(key)
		return cmd
	}
	var cmd tea.Cmd
	m.message, cmd = m.message.Update(key)
	return cmd
}

func (m *terminalUI) reviewKey(key tea.KeyMsg) tea.Cmd {
	review := m.review
	switch key.Type {
	case tea.KeyEsc:
		return m.closePlan()
	case tea.KeyLeft, tea.KeyRight:
		direction := 1
		if key.Type == tea.KeyLeft {
			direction = -1
		}
		review.index = (review.index + direction + len(review.proposals)) % len(review.proposals)
		m.planView.GotoTop()
		m.updatePlan()
	case tea.KeyCtrlT:
		review.deployTest = !review.deployTest
	case tea.KeySpace:
		id := review.proposals[review.index].ID
		review.selected[id] = !review.selected[id]
		m.notice = ""
	case tea.KeyTab:
		m.action = !m.action
	case tea.KeyEnter:
		if m.action {
			return m.approvePlan()
		}
	default:
		var cmd tea.Cmd
		m.planView, cmd = m.planView.Update(key)
		return cmd
	}
	return nil
}

func (m *terminalUI) approvePlan() tea.Cmd {
	request, err := m.review.approval()
	if err != nil {
		m.notice = err.Error()
		return nil
	}
	if m.chat.current.busy() {
		m.notice = "Attendi la fine del turno in corso."
		return nil
	}
	if err = m.chat.queue(request); err != nil {
		var httpError *apiError
		if !errors.As(err, &httpError) || httpError.Status != http.StatusConflict {
			m.notice = err.Error()
			return nil
		}
		cmd := m.closePlan()
		m.chat.say("\n%s\nRiapri Piano pronto per rivedere la versione corrente.\n", err)
		if refreshErr := m.chat.refresh(); refreshErr != nil {
			m.chat.say("\n%s\n", refreshErr)
		}
		m.updateLog(true)
		m.openPlan(true)
		if m.review != nil {
			m.notice = "Il piano è cambiato. Rileggi questa versione prima di approvarla."
		}
		return cmd
	}
	cmd := m.closePlan()
	if err := m.chat.refresh(); err != nil {
		m.chat.say("\n%s\n", err)
	}
	m.updateLog(true)
	return cmd
}

func (m *terminalUI) readyPlans() []proposal {
	var ready []proposal
	for _, proposal := range m.chat.current.State.Proposals {
		if m.chat.current.ready(proposal) {
			ready = append(ready, proposal)
		}
	}
	return ready
}

func (m *terminalUI) openPlan(automatic bool) {
	if m.review != nil || m.width == 0 || m.chat.pending != nil {
		return
	}
	current := m.chat.current
	ready := m.readyPlans()
	if len(ready) == 0 {
		if m.action {
			m.action = false
			m.message.Focus()
		}
		return
	}
	seen := m.seen[current.ID]
	if automatic {
		unseen := false
		for _, proposal := range ready {
			unseen = unseen || seen[proposal.ID] != current.ReviewTokens[proposal.ID]
		}
		if !unseen {
			return
		}
	}
	seen = make(map[string]string, len(ready))
	for _, proposal := range ready {
		seen[proposal.ID] = current.ReviewTokens[proposal.ID]
	}
	m.seen[current.ID] = seen
	m.review = &planReview{discovery: current, proposals: ready, selected: map[string]bool{}}
	m.action = false
	m.message.Blur()
	m.planView.GotoTop()
	m.updatePlan()
}

func (m *terminalUI) closePlan() tea.Cmd {
	m.review, m.action, m.notice = nil, false, ""
	return m.message.Focus()
}

func (m *terminalUI) updateLog(force bool) {
	if m.width == 0 || (!force && m.logSize == m.log.Len()) {
		return
	}
	atEnd := force || m.chatView.AtBottom()
	m.logSize = m.log.Len()
	m.chatView.SetContent(wrap(m.log.String(), m.width))
	if atEnd {
		m.chatView.GotoBottom()
	}
}

func (m *terminalUI) updatePlan() {
	if m.review != nil && m.width > 0 {
		m.planView.SetContent(wrap(planText(m.review.proposals[m.review.index]), m.width))
	}
}

func wrap(text string, width int) string {
	return ansi.Hardwrap(ansi.Wordwrap(text, width, ""), width, true)
}

func (m *terminalUI) View() string {
	if m.width == 0 {
		return ""
	}
	line := func(value string) string { return ansi.Truncate(terminalText(value), m.width, "…") }
	if m.review != nil {
		r := m.review
		proposal := r.proposals[r.index]
		marker, count := "[ ]", 0
		for _, selected := range r.selected {
			if selected {
				count++
			}
		}
		if r.selected[proposal.ID] {
			marker = "[x]"
		}
		deploy := "Ctrl+T Test, build e deploy in TEST per task [ ]"
		if r.deployTest {
			deploy = "Ctrl+T Test, build e deploy in TEST per task [x]"
		}
		action := fmt.Sprintf("Approva e accoda (%d)", count)
		if m.action {
			action = "› " + action + "  [Invio]"
		}
		return strings.Join([]string{
			line("Revisione del piano · " + r.discovery.Title),
			line(fmt.Sprintf("%s %d/%d  %s", marker, r.index+1, len(r.proposals), proposal.Title)),
			m.planView.View(), line(m.notice), line(deploy), line(action),
			line("← → Proposta   ↑ ↓ Scorri   Spazio Seleziona"), line("Tab Azione   Esc Torna in chat"),
		}, "\n")
	}
	title := "Carlo Discovery"
	if m.chat.current.ID > 0 {
		title = fmt.Sprintf("Discovery #%d · %s", m.chat.current.ID, m.chat.current.Title)
	}
	action := ""
	if len(m.readyPlans()) > 0 {
		action = "Piano pronto [Tab]"
		if m.action {
			action = "› Piano pronto [Invio]"
		}
	}
	return strings.Join([]string{line(title), m.chatView.View(), line(action), m.message.View(), line("↑ ↓ Scorri   /help Comandi")}, "\n")
}
