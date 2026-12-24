package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"unicode"
)

type approval struct {
	ID     int64             `json:"-"`
	IDs    []string          `json:"proposal_ids"`
	Tokens map[string]string `json:"review_tokens"`
}

type chat struct {
	ctx      context.Context
	api      *client
	out      io.Writer
	projects []project
	filter   project
	target   project
	current  discovery
	last     int64
	partial  strings.Builder
	pending  *approval
}

func (c *chat) say(format string, values ...any) {
	fmt.Fprint(c.out, terminalText(fmt.Sprintf(format, values...)))
}

func terminalText(text string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsControl(r) && r != '\n' && r != '\t' {
			return -1
		}
		return r
	}, text)
}

func (c *chat) getProject(key string) (project, error) {
	for _, item := range c.projects {
		if strings.EqualFold(item.Key, key) {
			return item, nil
		}
	}
	return project{}, fmt.Errorf("progetto %q non trovato", key)
}

func (c *chat) list(all bool) error {
	path := "/api/discoveries"
	if !all && c.filter.ID != 0 {
		path += fmt.Sprintf("?project_id=%d", c.filter.ID)
	}
	var items []discovery
	if err := c.api.request(c.ctx, http.MethodGet, path, nil, &items); err != nil {
		return err
	}
	if len(items) == 0 {
		c.say("Nessuna Discovery salvata. Usa /new per iniziare.\n")
		return nil
	}
	for _, item := range items {
		key := strconv.FormatInt(item.ProjectID, 10)
		for _, p := range c.projects {
			if p.ID == item.ProjectID {
				key = p.Key
				break
			}
		}
		c.say("  #%d  %s  [%s]  %s\n", item.ID, key, item.Status, item.Title)
	}
	c.say("Usa /open ID per aprire o riprendere una Discovery.\n")
	return nil
}

func (c *chat) open(id int64) error {
	var next discovery
	if err := c.api.request(c.ctx, http.MethodGet, discoveryPath(id), nil, &next); err != nil {
		return err
	}
	c.last = 0
	c.partial.Reset()
	c.current = next
	c.say("\nDiscovery #%d · %s [%s]\n", next.ID, next.Title, next.Status)
	c.showMessages()
	if next.busy() {
		c.say("Turno in corso sul server. /stop per interromperlo.\n")
	}
	c.showProposals()
	return nil
}

func (c *chat) refresh() error {
	var next discovery
	if err := c.api.request(c.ctx, http.MethodGet, discoveryPath(c.current.ID), nil, &next); err != nil {
		return err
	}
	c.current = next
	c.showMessages()
	return nil
}

func (c *chat) showMessages() {
	for _, msg := range c.current.Messages {
		if msg.Sequence <= c.last {
			continue
		}
		c.last = msg.Sequence
		switch msg.Role {
		case "user":
			c.say("\nTu: %s\n", msg.Content)
		case "assistant":
			if strings.TrimSpace(c.partial.String()) != strings.TrimSpace(terminalText(msg.Content)) {
				c.say("\nCarlo: %s\n", msg.Content)
			} else {
				c.say("\n")
			}
			c.partial.Reset()
		case "system":
			c.say("\n%s\n", msg.Content)
		}
	}
}

func (c *chat) start(fields []string) error {
	selected := c.filter
	if len(fields) >= 1 {
		found, err := c.getProject(fields[0])
		if err != nil {
			return err
		}
		selected = found
	} else if c.current.ID != 0 && selected.ID == 0 {
		for _, p := range c.projects {
			if p.ID == c.current.ProjectID {
				selected = p
				break
			}
		}
	}
	if selected.ID == 0 {
		for _, p := range c.projects {
			c.say("  %s  %s\n", p.Key, p.Name)
		}
		return errors.New("indica il progetto con /new PROGETTO")
	}
	c.target = selected
	c.current = discovery{}
	c.last = 0
	c.partial.Reset()
	c.say("Nuova Discovery per %s. Scrivi il primo messaggio.\n", selected.Key)
	return nil
}

func (c *chat) send(content string) error {
	if c.current.busy() {
		return errors.New("Carlo sta ancora lavorando. Puoi usare /stop o riprendere dopo")
	}
	if c.current.ID == 0 {
		if c.target.ID == 0 {
			return errors.New("usa /open ID o /new PROGETTO prima di scrivere")
		}
		title := []rune(content)
		if len(title) > 100 {
			title = title[:100]
		}
		request := map[string]any{"project_id": c.target.ID, "title": string(title), "message": content}
		var next discovery
		if err := c.api.request(c.ctx, http.MethodPost, "/api/discoveries", request, &next); err != nil {
			return err
		}
		c.current = next
		c.say("Discovery #%d creata per %s.\n", next.ID, c.target.Key)
	} else {
		var next discovery
		if err := c.api.request(c.ctx, http.MethodPost, discoveryPath(c.current.ID)+"/messages",
			map[string]string{"content": content}, &next); err != nil {
			return err
		}
		c.current = next
	}
	c.showMessages()
	if c.current.busy() {
		c.say("Carlo sta elaborando. /stop per interrompere.\n")
	}
	return nil
}

func (c *chat) showProposals() {
	for _, p := range c.current.State.Proposals {
		status := "in preparazione"
		switch {
		case p.CreatedTask != "":
			status = p.CreatedTask
		case p.PlanningError != "" || p.ValidationError != "":
			status = strings.TrimSpace(p.PlanningError + " " + p.ValidationError)
		case p.Draft != nil && p.DraftSource != "":
			status = "da rivedere"
		}
		c.say("  %s  %s [%s]\n", p.ID, p.Title, status)
	}
	if len(c.current.State.Proposals) > 0 {
		c.say("Usa /plan ID per leggere il piano o /queue ID per rivederlo e accodarlo.\n")
	}
}

func (c *chat) review(ids []string, queue bool) error {
	if c.current.ID == 0 {
		return errors.New("apri una Discovery")
	}
	if err := c.refresh(); err != nil {
		return err
	}
	if len(ids) == 0 {
		if queue {
			return errors.New("specifica almeno una proposta con /queue ID")
		}
		c.showProposals()
		return nil
	}
	if queue && c.current.busy() {
		return errors.New("attendi che Carlo finisca di preparare le proposte")
	}
	tokens := make(map[string]string, len(ids))
	for _, id := range ids {
		index := slices.IndexFunc(c.current.State.Proposals, func(p proposal) bool { return p.ID == id })
		if index < 0 {
			return fmt.Errorf("proposta %q non trovata", id)
		}
		p := c.current.State.Proposals[index]
		if p.Draft == nil {
			return fmt.Errorf("il piano di %q non è ancora disponibile", id)
		}
		token := c.current.ReviewTokens[p.ID]
		if queue && (token == "" || p.DraftSource == "" || p.CreatedTask != "" || p.PlanningError != "" || p.ValidationError != "") {
			return fmt.Errorf("la proposta %q non è pronta per essere accodata", id)
		}
		tokens[id] = token
		c.say("\n%s · %s\n%s\n", p.ID, p.Title, p.Goal)
		if len(p.DependsOn) > 0 {
			c.say("Dipendenze: %s\n", strings.Join(p.DependsOn, ", "))
		}
		c.say("\n%s\n\n%s\n", p.Draft.Brief, p.Draft.Plan)
		for _, child := range p.Draft.Metadata.Children {
			c.say("\n• %s · %s\n", child.Title, child.Objective)
			for _, acceptance := range child.Acceptance {
				c.say("  - %s\n", acceptance)
			}
		}
		if delivery := p.Draft.Metadata.Delivery; delivery.Summary != "" {
			c.say("\nConsegna: %s\n", delivery.Summary)
			for _, output := range delivery.Outputs {
				c.say("  - %s\n", output)
			}
			for _, artifact := range delivery.Artifacts {
				c.say("  - %s\n", artifact.Path)
			}
		}
		for _, check := range p.Draft.Metadata.Checks {
			c.say("Verifica: %s\n", check)
		}
	}
	if queue {
		c.pending = &approval{ID: c.current.ID, IDs: ids, Tokens: tokens}
		c.say("\nCrea e accoda %s sul server? Digita «sì» per confermare.\n", strings.Join(ids, ", "))
	}
	return nil
}

func (c *chat) confirm(answer string) error {
	pending := c.pending
	c.pending = nil
	if !strings.EqualFold(answer, "sì") && !strings.EqualFold(answer, "si") && !strings.EqualFold(answer, "yes") {
		c.say("Conferma annullata.\n")
		return nil
	}
	var tasks []createdTask
	if err := c.api.request(c.ctx, http.MethodPost, discoveryPath(pending.ID)+"/tasks", pending, &tasks); err != nil {
		return err
	}
	for _, task := range tasks {
		c.say("Accodato sul server: %s · %s\n", task.ID, task.Title)
	}
	return c.refresh()
}

func (c *chat) handleEvent(e event) error {
	switch e.Type {
	case "client.disconnected":
		c.say("\nConnessione eventi interrotta. Riconnessione in corso…\n")
		return nil
	case "client.reconnected":
		c.say("Connessione eventi ripristinata.\n")
		if c.current.ID != 0 {
			return c.refresh()
		}
		return nil
	case "client.unauthorized":
		return errors.New("sessione scaduta. Riapri carlo-discovery per accedere di nuovo")
	}
	if e.DiscoveryID != c.current.ID || c.current.ID == 0 {
		return nil
	}
	switch e.Type {
	case "discovery.message.delta":
		if c.current.busy() && c.current.Turn.ID == e.Payload.TurnID {
			delta := terminalText(e.Payload.Delta)
			if c.partial.Len() == 0 {
				c.say("\nCarlo: ")
			}
			c.partial.WriteString(delta)
			fmt.Fprint(c.out, delta)
		}
	case "discovery.response.completed":
		return c.refresh()
	case "discovery.turn.started":
		return c.refresh()
	case "discovery.turn.completed", "discovery.turn.failed", "discovery.turn.interrupted", "discovery.tasks.created", "discovery.message.queued":
		if err := c.refresh(); err != nil {
			return err
		}
		if c.current.Turn != nil && c.current.Turn.Error != "" {
			c.say("\nTurno: %s\n", c.current.Turn.Error)
		}
		if c.current.Turn != nil && c.current.Turn.ID == e.Payload.TurnID && !c.current.busy() {
			c.partial.Reset()
		}
		if e.Type == "discovery.turn.completed" {
			c.showProposals()
		}
	}
	return nil
}

func (c *chat) command(line string) (bool, error) {
	if c.pending != nil {
		return false, c.confirm(line)
	}
	if !strings.HasPrefix(line, "/") {
		return false, c.send(line)
	}
	fields := strings.Fields(line)
	switch fields[0] {
	case "/quit", "/exit":
		return true, nil
	case "/list":
		return false, c.list(len(fields) == 2 && fields[1] == "all")
	case "/open":
		if len(fields) != 2 {
			return false, errors.New("uso: /open ID")
		}
		id, err := strconv.ParseInt(fields[1], 10, 64)
		if err != nil || id < 1 {
			return false, errors.New("indica l’ID numerico della Discovery")
		}
		return false, c.open(id)
	case "/new":
		return false, c.start(fields[1:])
	case "/plan", "/queue":
		return false, c.review(fields[1:], fields[0] == "/queue")
	case "/stop":
		if !c.current.busy() {
			return false, errors.New("nessun turno in corso")
		}
		var next discovery
		if err := c.api.request(c.ctx, http.MethodPost, discoveryPath(c.current.ID)+"/stop", nil, &next); err != nil {
			return false, err
		}
		c.current = next
		c.say("Interruzione richiesta al server.\n")
	case "/help":
		c.say("/list [all]   Elenca le Discovery salvate\n/open ID      Apri la cronologia e riprendi la chat\n" +
			"/new [KEY]    Nuova Discovery\n/plan [ID]    Mostra proposte e piani\n/queue ID…    Rivedi, conferma e accoda i task\n" +
			"/stop         Interrompi il turno\n/quit         Esci\n")
	default:
		return false, errors.New("comando sconosciuto. Usa /help")
	}
	return false, nil
}
