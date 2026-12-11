# Investment Research Archive

[English](README.md) · Deutsch

Unternehmensberichte recherchieren und Antworten bis zur Originalseite nachvollziehen.
PDFs oder Texte importieren, das Archiv durchsuchen und Fragen über mehrere Quellen stellen.

**Lokale Einzelplatzanwendung in aktiver Entwicklung.**

## Tech-Stack

| Bereich | Technologien und Aufgabe |
| --- | --- |
| Frontend | Next.js, React, TypeScript und Tailwind CSS für Recherche und PDF-Ansicht |
| Backend | Python, FastAPI und Pydantic für die Prüfung von Anfragen und einen gemeinsamen API-Vertrag |
| Daten und Import | PostgreSQL, SQLAlchemy und Alembic für Archivdaten und Migrationen. SeaweedFS speichert die Originale. Celery und Redis übernehmen die Hintergrundverarbeitung. |
| RAG | PostgreSQL Weighted OR, OpenAI-Embeddings, Pinecone und Reciprocal Rank Fusion. GPT-6.2 Sol ist der Standard für Antworten und Belegprüfung. |
| Observability | OpenTelemetry mit optionalem LangSmith-Export für Laufzeiten und Modellverbrauch |
| Tests und Betrieb | pytest, Playwright und GitHub Actions für automatisierte Prüfungen. Docker Compose startet den lokalen Stack. |

## Demo mit Amazon: Prognose und tatsächliche Q3-Zahlen

Wie schnitten Amazons Nettoumsatz und operatives Ergebnis im dritten Quartal 2026 im Vergleich
zur Prognose aus dem Q2-Bericht ab?

![Rechercheansicht mit der Amazon-Frage, dem gesamten Archiv als Suchbereich und optionalen Quellenfiltern](docs/assets/screenshots/08-amazon-research-question.png)

Der Nettoumsatz von **201,9 Mrd. USD** lag innerhalb der Prognose. Das operative Ergebnis von
**28,1 Mrd. USD** lag darüber. Zu jeder Aussage zeigt die App die passenden Belege auf Seite 4
des Q2-Berichts und Seite 1 des Q3-Berichts samt Links zu den Original-PDFs.

![Validierte Antwort zu Amazon mit vollständiger Belegabdeckung und ausgeklappten Zitaten aus beiden Quartalsberichten](docs/assets/screenshots/09-amazon-validated-answer.png)

Ein Klick auf den Beleg zum Nettoumsatz zeigt das genaue Zitat oberhalb von Seite 4 des
originalen Q2-PDFs. Auf der Seite sind beide Prognosespannen für Q3 sichtbar.

![Originalquellenansicht mit dem genauen Zitat zum Nettoumsatz und beiden Q3-Prognosespannen auf Seite 4 des Amazon-Q2-PDFs](docs/assets/screenshots/10-amazon-original-source.png)

## Architektur

```mermaid
flowchart TD
    Q[Frage und Dokumentauswahl] --> L[Stichwortsuche in PostgreSQL]
    Q --> D[OpenAI-Embeddings und Pinecone-Vektorsuche]
    L --> F[RRF und gezielte Nachsuche]
    D --> F
    F --> C[Bis zu acht zulässige Chunks auswählen]
    C --> G[Aussagen entwerfen und Quellen-IDs auswählen]
    G --> V[Originalzitate ermitteln und Aussagen gemeinsam prüfen]
    V --> A[Validierte Antwort mit Links zu den Originalquellen]
```

Die Stichwortsuche verwendet standardmäßig Weighted OR. Reciprocal Rank Fusion (RRF) führt die
Stichwort- und Vektorränge zusammen. Eine gezielte Nachsuche kann Belege in einem genannten
Bericht, Quartal oder einer benachbarten Passage ergänzen. Das Modell wählt Quellen-IDs aus.
Der Server ermittelt die exakten Textstellen und prüft ihre Zulässigkeit. Ein separater
Modellaufruf prüft gesammelt, ob alle vorgeschlagenen Aussagen durch die Textstellen gestützt
werden. Fehlende oder widersprüchliche Belege zeigt die App ausdrücklich an.

Celery-Worker übernehmen den Import. PostgreSQL hält die maßgeblichen Datensätze, die
unveränderlichen Originale liegen in S3-kompatiblem Speicher, und der Pinecone-Index lässt sich
neu aufbauen. Das Archiv ist auch direkt per Stichwort, semantisch oder hybrid durchsuchbar
und lässt sich etwa nach Unternehmen, Datum und Dokumenttyp filtern.

[Systemdesign](docs/02-system-design.md) ·
[Details zur Suche](backend/src/investment_research/modules/research/README.md#live-source-id-context-expansion) ·
[Transcript-Verarbeitung](backend/src/investment_research/modules/processing/README.md#ownership-and-provenance) ·
[Fallbeispiel zur Aufteilung von Belegen](docs/13-m1-5-rag-quality-plan.md#country-abbreviation-amendment-2026-10-13)

## Evaluation und Observability

Die Antwort-Evaluation umfasst **200 Fälle** in zwei Katalogen. Die Tabelle zeigt den Verlauf
vom Terra-Pilot bis zu den Live-Läufen mit Sol.

| Testphase | Ergebnis beim ersten Versuch |
| --- | ---: |
| GPT-5.6 Terra für Antworten und Belegprüfung | 8/12 beantwortbare Fälle erfüllten die Bewertungskriterien. 3/3 erwartete Enthaltungen. |
| GPT-6.2 Sol für Antworten, GPT-5.6 Terra für die Belegprüfung | 45/50 akzeptierte Antworten deckten die gefragten Fakten ab |
| Sol für beide Rollen, erster Live-Block | 18/20 validiert |
| Sol für beide Rollen, drei weitere Live-Blöcke | 21/21, 20/20 und 16/20 validiert |
| Sol für beide Rollen, 25 zusätzliche Fragen | 24/25 validiert |

In den fünf Sol-Liveblöcken wurden **99 von 106 Antworten (93,4 %)** beim ersten Versuch
validiert. Fehlgeschlagene Fälle wurden untersucht, korrigiert und gezielt erneut geprüft.
Im letzten geprüften Stand über mehrere Versionen und Nachtests erreichten **200 von 200 Fällen
das erwartete Ergebnis**. Dazu zählen **181 akzeptierte Antworten** und **19 erwartete
Enthaltungen**. Die jüngsten Ergebnisse stammen aus 153 vollständigen App-Ausführungen und
47 Live-Modellprüfungen mit gespeicherten Retrieval-Kontexten. Ein vollständiger Lauf auf
einem einzigen Code-Stand steht noch aus.

In einem Lauf mit der hybriden Standardsuche über **131 Dokumentversionen** erreichten bei
**82 von 90 beantwortbaren Fällen** alle ursprünglich markierten Fundstellen den finalen
Kontext. Mit geprüften gleichwertigen Passagen waren es **90 von 90**. Luna-Reranking war
deaktiviert. Beide Werte stammen aus demselben Lauf mit einem Katalog, der auch zur
Verbesserung der Suche diente.

OpenTelemetry zeigt Laufzeiten und Modellverbrauch für Suche, Antwortgenerierung und
Belegprüfung. Der optionale Export nach LangSmith enthält technische Messdaten. In den
lokalen Eval-Berichten sieht man zudem die Ränge erwarteter Belege und die Ablehnungsgründe
für einzelne Aussagen.

[Retrieval-Ergebnisse](eval/second-whole-archive-retrieval-100.md) ·
[Erweiterte Evaluation](eval/expanded-archive-evaluation.md) ·
[Evaluationsablauf](eval/README.md) ·
[Vergleich der Sammelprüfung](docs/13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)

## Lokal starten

Docker Compose einrichten und OpenAI- sowie Pinecone-Zugangsdaten und Budget nach Anleitung
konfigurieren. Für die Demo freigegebene öffentliche oder synthetische Dokumente verwenden.
Bei Live-Aufrufen können Providerkosten anfallen. [Einrichtungsanleitung](docs/development.md#install)

Im Hauptordner des Repositorys ausführen:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --build --detach --wait
```

<http://127.0.0.1:3000> öffnen, ein Demo-Dokument importieren, auf **Searchable** warten und eine
Frage stellen. Anschließend einen Beleg im Original öffnen.

[Synthetische Demo](docs/14-m1-5-portfolio.md#4-safe-owner-run-local-demonstration) ·
[LangSmith-Einrichtung](docs/development.md#optional-local-langsmith-tracing) ·
[Entwicklung und Tests](docs/development.md#verify-changes)
