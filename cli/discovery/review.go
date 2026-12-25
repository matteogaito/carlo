package main

import (
	"fmt"
	"strings"
)

type planReview struct {
	deployTest bool
	discovery  discovery
	proposals  []proposal
	index      int
	selected   map[string]bool
}

func (r *planReview) approval() (*approval, error) {
	request := &approval{DeployTest: r.deployTest, ID: r.discovery.ID, Tokens: map[string]string{}}
	for _, proposal := range r.proposals {
		if !r.selected[proposal.ID] {
			continue
		}
		for _, reference := range proposal.DependsOn {
			resolved := false
			for _, dependency := range r.discovery.State.Proposals {
				if (dependency.ID == reference || dependency.Title == reference) &&
					(dependency.CreatedTask != "" || r.selected[dependency.ID]) {
					resolved = true
					break
				}
			}
			if !resolved {
				return nil, fmt.Errorf("seleziona prima anche la dipendenza %s", reference)
			}
		}
		request.IDs = append(request.IDs, proposal.ID)
		request.Tokens[proposal.ID] = r.discovery.ReviewTokens[proposal.ID]
	}
	if len(request.IDs) == 0 {
		return nil, fmt.Errorf("seleziona almeno una proposta con Spazio")
	}
	return request, nil
}

func planText(p proposal) string {
	var text strings.Builder
	fmt.Fprintf(&text, "%s · %s\n\nObiettivo\n%s\n", p.ID, p.Title, p.Goal)
	if len(p.DependsOn) > 0 {
		fmt.Fprintf(&text, "\nDipendenze: %s\n", strings.Join(p.DependsOn, ", "))
	}
	fmt.Fprintf(&text, "\nBrief\n%s\n\nPiano\n%s\n", p.Draft.Brief, p.Draft.Plan)
	writeList := func(label string, values []string) {
		if len(values) > 0 {
			fmt.Fprintf(&text, "\n%s\n  • %s\n", label, strings.Join(values, "\n  • "))
		}
	}
	writeDelivery := func(delivery planDelivery) {
		if delivery.Summary == "" {
			return
		}
		fmt.Fprintf(&text, "\nConsegna\n%s\n", delivery.Summary)
		writeList("Riferimenti", delivery.Evidence)
		writeList("Output", delivery.Outputs)
		for _, artifact := range delivery.Artifacts {
			fmt.Fprintf(&text, "  • %s  %s\n", artifact.Label, artifact.Path)
		}
		writeList("Comandi di consegna", delivery.Commands)
		writeList("Verifica di integrazione", delivery.Integration)
	}
	if len(p.Draft.Metadata.Children) > 0 {
		fmt.Fprintln(&text, "\nTask")
	}
	for index, child := range p.Draft.Metadata.Children {
		fmt.Fprintf(&text, "\n%d. %s\n   %s\n", index+1, child.Title, child.Objective)
		writeList("Interfacce", child.Interfaces)
		writeList("Vincoli", child.Constraints)
		writeList("Criteri di accettazione", child.Acceptance)
		writeDelivery(child.Delivery)
	}
	writeDelivery(p.Draft.Metadata.Delivery)
	writeList("Verifiche finali", p.Draft.Metadata.Checks)
	return terminalText(strings.TrimSpace(text.String()))
}
