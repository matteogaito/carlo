# Consegna di CARLO

CARLO comprende backend Python, worker e frontend web. La consegna del backend
è il checkout con dipendenze bloccate in `backend/uv.lock` e migrazioni Alembic;
non esiste attualmente un eseguibile desktop o uno ZIP autonomo del servizio.

## Preparazione e verifiche

- Prerequisiti: Python/uv, Node/npm e PostgreSQL, come descritto nel README.
- Verifica del progetto: `make test` (usa il database di test configurato).
- Build dell'interfaccia: `make build`.
- Artefatto web: `frontend/dist/`; verificare `test -s frontend/dist/index.html`.
- Riportare il commit/checkpoint e le verifiche svolte, senza includere `.env`,
  chiavi, database, log o credenziali negli artefatti.

## Installazione separata dalla build

`make deploy` installa il checkout sotto `~/.local/lib/carlo`, ricostruisce il
frontend, applica le migrazioni e riavvia il servizio utente. Richiede una richiesta
esplicita di deploy; non è un comando di validazione o una conseguenza automatica
di un task completato. Le configurazioni e i dati persistenti restano separati.
Per sola revisione/consegna del codice, lasciare il riavvio all'operatore.

## Istruzioni degli agenti

Le skill `skills/` e le policy `prompts/` sono parte della consegna. La sola skill
di planning è `carlo-planning`, adattata da quattro workflow di Matt Pocock e
dotata della relativa attribuzione MIT. Non assegnare carlo-superpowers ai profili.
