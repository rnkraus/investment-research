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

Mit **Focus** kannst du bis zu drei durchsuchbare Dokumente priorisieren. Die Suche
berücksichtigt weiterhin das übrige gefilterte Archiv. **Selected documents** beschränkt
die Suche auf die angekreuzten Dokumente. Kombinierst du beides, musst du alle
Fokusdokumente ankreuzen. [Verteilung der Treffer](docs/02-system-design.md#focus-documents)

Dieselbe Suche kann auch ohne Antwort enden. **Sources only** listet die gefundenen Textstellen
als Suchtreffer mit Seite, Veröffentlichungsdatum und Link zum Original. **Export prompt** liefert
einen Markdown-Prompt für Chat-Assistenten und, sofern verfügbar, die exakte API-Anfrage.
Beides lässt sich kopieren oder herunterladen. Beide Modi überspringen die Antworterstellung
und die Evidenzprüfung. Das Archiv prüft extern erzeugte Antworten nicht anhand der Originale.
[Ausgabemodi](docs/02-system-design.md#prompt-export-and-sources-only)

Celery-Worker übernehmen den Import. PostgreSQL hält die maßgeblichen Datensätze, die
unveränderlichen Originale liegen in S3-kompatiblem Speicher, und der Pinecone-Index lässt sich
neu aufbauen. Das Archiv ist auch direkt per Stichwort, semantisch oder hybrid durchsuchbar
und lässt sich etwa nach Unternehmen, Datum und Dokumenttyp filtern.

[Systemdesign](docs/02-system-design.md) ·
[Details zur Suche](backend/src/investment_research/modules/research/README.md#live-source-id-context-expansion) ·
[Transcript-Verarbeitung](backend/src/investment_research/modules/processing/README.md#ownership-and-provenance) ·
[Fallbeispiel zur Aufteilung von Belegen](docs/13-m1-5-rag-quality-plan.md#country-abbreviation-amendment-2026-10-13)

## Evaluation und Observability

| Reihenfolge | Test | Zentrale Frage |
| --- | --- | --- |
| 01 · bis 8. Dez. | 200 Fälle | Sind Antworten und Enthaltungen begründet? |
| 02 · 14. Dez. | 50 neue Fragen | Findet die Suche mindestens einen brauchbaren Beleg? |
| 03 · 14.–15. Dez. | Gold v1 · 50 weitere neue Fragen | Enthält der finale Kontext alle erforderlichen Belege? |

### 01 · Antwortqualität prüfen · bis 8. Dezember 2026

![Sol bestand die Belegprüfung in 99 von 106 Fällen sofort. Nach gezielten Nachtests lagen 181 akzeptierte Antworten und 19 korrekte Enthaltungen vor.](eval/figures/answer-quality.de.svg)

**Warum wurden Antworten abgelehnt?** Bei einem Margenvergleich stimmten die Zahlen,
doch aus den zitierten Zeilen ging die geforderte GAAP-Grundlage nicht hervor. Nachdem
die Suche ausdrücklich als GAAP gekennzeichnete Zeilen bevorzugte, bestand der Vergleich
die Belegprüfung.

Die **200 geprüften Fälle** umfassen 153 vollständige App-Läufe und 47 Modelltests
mit gespeicherten Textstellen. Ein gemeinsamer Durchlauf auf einem einzigen
Versionsstand steht noch aus.

<details>
<summary>Erstversuche nach Modell und Testgruppe</summary>

Die Testgruppen und Bewertungskriterien unterschieden sich.

| Testphase | Ergebnis beim ersten Versuch |
| --- | ---: |
| GPT-5.6 Terra für Antworten und Belegprüfung | 8/12 beantwortbare Fälle erfüllten die Bewertungskriterien. 3/3 erwartete Enthaltungen. |
| GPT-6.2 Sol für Antworten, GPT-5.6 Terra für die Belegprüfung | 45/50 akzeptierte Antworten deckten die gefragten Fakten ab |
| Sol für beide Rollen, erster Live-Block | 18/20 validiert |
| Sol für beide Rollen, drei weitere Live-Blöcke | 21/21, 20/20 und 16/20 validiert |
| Sol für beide Rollen, 25 zusätzliche Fragen | 24/25 validiert |

</details>

In einem Lauf mit der hybriden Standardsuche über **131 Dokumentversionen** erreichten bei
**82 von 90 beantwortbaren Fällen** alle ursprünglich markierten Fundstellen den finalen
Kontext. Mit geprüften gleichwertigen Passagen waren es **90 von 90**. Luna-Reranking war
deaktiviert. Beide Werte stammen aus demselben Lauf mit einem Katalog, der auch zur
Verbesserung der Suche diente.

### 02 · Warum wir das Reranking erweitert haben · 14. Dezember 2026

Für diesen Belastungstest entwickelten wir [50 neue, bewusst anspruchsvolle Fragen](eval/retrieval-challenge-v1.csv)
ohne vorab geprüfte Referenzantworten. Manche umschrieben den gesuchten Begriff,
andere verlangten Vergleiche zwischen Unternehmen oder Quartalen. Fünf fragten
gezielt nach Angaben, die im Archiv fehlen könnten.

Bei solchen Fragen kann eine relevante Passage andere Begriffe verwenden oder
nur einen Teil der Frage beantworten und deshalb weiter hinten landen.
**48 von 155 als brauchbar bewerteten Treffern (31 %) lagen außerhalb der Top 20.**
Bei sechs Fragen betraf das alle brauchbaren Treffer. Die 31 % gelten für diesen
Fragensatz. Wie häufig das bei typischen Nutzerfragen vorkommt, haben wir nicht gemessen.

![48 von 155 brauchbaren Treffern lagen außerhalb der Top 20. Der frühere Reranker sah 45 davon nie. Luna Pointwise bewertet den gesamten Kandidatenpool.](eval/figures/challenge-before-after.de.svg)

Luna Pointwise bewertet jede gefundene Passage einzeln, ohne eine weitere Suche
auszulösen. Für den Vergleich haben wir dieselben Fragen ohne Antwortgenerierung
getestet. Ein separates Modell bewertete jeweils die ausgewählten Passagen.

| Fragen mit mindestens einem … | Hybridsuche ohne Luna | Bisheriges Luna-Reranking | Luna Pointwise |
| --- | ---: | ---: | ---: |
| brauchbaren Beleg | 31/50 | 35/50 | **38/50** |
| direkten Beleg für einen Teil der Frage | 17/50 | 22/50 | **26/50** |

Bei einer [nachträglichen Quellenprüfung](eval/retrieval-experiments-2026-12.md#seven-mode-source-check)
konnten wir 34 der 38 positiven Pointwise-Fälle bestätigen. Die Modellurteile
waren uns dabei bekannt. Welche Fragen das Archiv überhaupt beantworten konnte,
blieb offen. Für den folgenden Gold-Benchmark legten wir die Referenzbelege vorab fest.

### 03 · Gold v1 mit weiteren 50 neuen Fragen · 14.–15. Dezember 2026

Für Gold v1 haben wir **50 neue Fragen** zu bereits geprüften Fundstellen formuliert.
Die Fragen aus Experiment 02 wurden hier nicht wiederverwendet.
Von den **38 Entwicklungsfragen** waren 35 beantwortbar, von den **12 Reservefragen**
zehn. Die übrigen fünf Fragen zielten auf fehlende Belege. Gold v1 testete ausschließlich die Suche.

Alle sieben Varianten beginnen mit **Hybrid Search**. Die App sucht mit der
Originalfrage nach Stichwörtern und semantisch ähnlichen Textstellen und
kombiniert beide Ranglisten.

| Verfahren | Was ändert sich bei der Suche? |
| --- | --- |
| **Query Decomposition (Auto)** | Erkennt die App mehrere Suchziele, etwa Nachfrage und Lieferengpässe, kann der Planer für jedes Ziel eine eigene Stichwortsuche ergänzen. |
| **Query Decomposition (Always)** | Der Planer prüft jede Frage auf mögliche Teilfragen, auch einfache Faktenfragen. Wie bei Auto verwendet die Vektorsuche nur die Originalfrage. |
| **Query Expansion** | Der Planer ergänzt bis zu zwei alternative Suchanfragen, etwa zur Vermietung von Rechenkapazität bei einer Frage nach Nachfrage. Jede Erweiterung nutzt sowohl Stichwort- als auch Vektorsuche. |
| **+ Luna** | Luna Pointwise bewertet die gefundenen Passagen einzeln und sortiert sie nach Relevanz. Dieser Schritt löst keine weitere Suche aus. |

![Query Expansion + Luna erreichte 32/35 vor der Belegprüfung, 35/35 danach und 10/10 im Reservetest.](eval/figures/gold-v1-overview.de.svg)

**Den größten Gewinn brachte Luna.** Vor der Nachprüfung stieg die vollständige
Abdeckung von 25 auf 30 Fragen. Zusätzliche Suchen mit Luna erreichten 32.
Die automatische Fragezerlegung brachte mit und ohne Luna keinen weiteren Gewinn.
Bei durchgängiger Zerlegung sank die Abdeckung von 25 auf 23 Fragen.

**Nachträgliche Belegprüfung.** Bei drei Entwicklungsfragen enthielt der Kontext
gleichwertige Textstellen. Mit vier zusätzlich anerkannten Passagen stieg die
Abdeckung für Zusatzsuchen mit Luna von **32/35 auf 35/35**. Diese Nachprüfung
ging von der besten Variante aus und kann sie begünstigen. Die mittlere Spalte zeigt die
Nachprüfung. Für die Reserve galten die ursprünglichen Kriterien.

#### Wo gingen Belege verloren und was haben wir geändert?

**Bei vier der fünf unvollständigen Reservefragen hatte die Suche den Beleg bereits gefunden.**
Er fiel bei der Auswahl der höchstens acht Textstellen für das Antwortmodell heraus.
Die frühere Luna-Variante ergänzte die Standardauswahl nur aus den ersten 20 Treffern
der kombinierten Rangliste. Im neuen Pointwise-Modus bewertet Luna alle eindeutigen
Kandidaten einzeln, bevor die App den Kontext zusammenstellt. Bei A34 gelangte so
ein Beleg von **Rang 33 auf Platz 3** im finalen Kontext. Alle vier Fälle wurden
vollständig abgedeckt, ohne die Grenze von acht Textstellen oder 24.000 Zeichen anzuheben.

**Bei der fünften Frage (A07) fehlte der Beleg schon in der Trefferliste.**
Hier half im Experiment Query Expansion. Zusätzliche Stichwort- und Vektorsuchen
brachten die Passage auf Rang 13 der kombinierten Liste. Luna wählte sie für Platz 2
im Kontext aus. Query Expansion ist bisher nur im Benchmark integriert.

**Separater Antworttest · 5/5 korrekte Enthaltungen.** Bei allen fünf Fragen meldete
die App wie erwartet, dass die Belege nicht ausreichen. Dieser Test verwendete
die Hybridsuche mit Luna Pointwise und GPT-6.2 Sol für Antworten und Belegprüfung.
Query Expansion war aus. Die fünf Ergebnisse zählen nicht zur Belegabdeckung.

[Versuchsablauf, Kosten und Ergebnisse](eval/retrieval-experiments-2026-12.md)

### Monitoring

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
