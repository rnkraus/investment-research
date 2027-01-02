# Archive Feature

This directory owns the English archive workflow presented by the home page. It coordinates
browser state and calls the shared API client; it does not define transport payloads, access
PostgreSQL, or parse document content.

## Current files

| File                            | Responsibility                                                                         |
| ------------------------------- | -------------------------------------------------------------------------------------- |
| `copy.ts`                       | Centralizes English feature text and defaults for later localization.                  |
| `research-workspace.tsx`        | Composes the compact header, collapsible import panel, and archive research workspace. |
| `archive-research.tsx`          | Loads the saved-document catalog and coordinates explicit research scope.              |
| `archive-passage-search.tsx`    | Owns the archive query, search controls and request lifecycle.                         |
| `archive-matches.tsx`           | Filters returned matches, expands passages and previews the selected original.         |
| `archive-match-text.ts`         | Prepares literal highlights and bounded text previews.                                 |
| `page-location.ts`              | Names the page of a passage and says if its text was read from an image.               |
| `keyword-strategy-select.tsx`   | Shares the keyword strategy choices and default between both views.                    |
| `document-selection.ts`         | Keeps bounded selection and empty-scope admission independent of React.                |
| `document-deletion.ts`          | Tracks explicit deletion IDs and bounded, cancellation-aware receipt reads.            |
| `document-deletion-panel.tsx`   | Confirms permanent deletion and displays pending, uncertain, and completed cleanup.    |
| `document-workflow.tsx`         | Captures one PDF or pasted-text original and polls its background-processing status.   |
| `sec-workspace.tsx`             | Checks availability and manages SEC review and confirmation.                           |
| `sec-confirmation.ts`           | Preserves ordered request identities and distinguishes rejection from lost responses.  |
| `sec-import-progress.tsx`       | Shows the accepted job, individual outcomes and processing readiness.                  |
| `sec-import-history.tsx`        | Lists recent workspace imports and opens the selected job in the progress view.        |
| `sec-recovery.ts`               | Rechecks availability and retry eligibility for the selected original positions.       |
| `sec-progress.ts`               | Derives progress totals and the next status check from a validated snapshot.           |
| `sec-company-search.tsx`        | Handles explicit issuer selection and cancels superseded searches.                     |
| `sec-filings.tsx`               | Presents SEC form and date filters, history controls and filing metadata.              |
| `sec-documents.tsx`             | Loads a filing index on demand and displays the ordered selection.                     |
| `sec-selection.ts`              | Derives checkbox state and selection limits from the current draft and API hints.      |
| `sec-discovery.ts`              | Validates page transitions and builds mutually exclusive history queries.              |
| `processing-versions.tsx`       | Compares the active document output with the configured target for each stage.         |
| `processing-state.ts`           | Coordinates cancellable status reads for uploads and SEC imports.                      |
| `publication-date.ts`           | Formats the user's local calendar day for the editable publication-date default.       |
| `research-session.ts`           | Reduces validated SSE events into one ordered, fail-closed UI result.                  |
| `research-workflow.tsx`         | Coordinates the question, spelling check, research stream, and answer display.         |
| `research-request.ts`           | Builds the research request and formats usage, spelling, and citation labels.          |
| `research-output.ts`            | Formats prompt-export and sources-only labels, links, costs, and download files.       |
| `research-output-panel.tsx`     | Renders exported prompts with copy and download, and sources-only search hits.         |
| `use-research-model-options.ts` | Loads model options and keeps both model choices inside the offered set.               |
| `research-model-settings.tsx`   | Renders the generation and support model selects.                                      |
| `research-progress.tsx`         | Shows the running research stages.                                                     |
| `research-citation.tsx`         | Renders one grouped citation with its original link and cited text.                    |
| `citation-preview.tsx`          | Shows the cited original in a large panel on wide screens.                             |
| `company-details-form.tsx`      | Edits the name, ticker and further names of one company.                               |
| `sidebar-dialogs.tsx`           | Opens the company form and renames one document.                                       |
| `sidebar-resizer.tsx`           | Changes the width of the document sidebar by mouse or arrow keys.                      |
| `sidebar-width.ts`              | Limits the width and keeps it in this browser.                                         |
| `retrieval-context.tsx`         | Displays ordered selected passages separately from validated answer citations.         |
| `source-anchor.ts`              | Verifies exact pasted-text ranges and checksums using Unicode code points.             |
| `source-viewer.tsx`             | Resolves and renders an authorized immutable PDF or pasted-text source.                |
| `pdf-source.tsx`                | Shows the original PDF and the optional marked page.                                   |
| `page-view.ts`                  | Waits a bounded time for a marked page.                                                |
| `original-viewer.tsx`           | Opens a complete authorized original without claiming citation validation.             |

## Workspace presentation

The home page is a dark research workspace with separate **Research** and **Search archive**
views. Switching views keeps the question draft and search state. The left sidebar
offers **New document**, which opens an inline import panel and moves keyboard focus to it. Closing
returns focus to the trigger. The panel stays mounted while hidden: import drafts, selected dates,
active PDF/text uploads and their processing polls are preserved. The workspace refreshes
the catalog after capture and observed processing transitions. On automatic refresh,
revalidate selected and focused document versions across pages with the active filters.
An unavailable selection blocks a scoped question until the user resolves it.

The three-dot menu of a company group opens its name, ticker and further names. The menu of a
document renames this one document; renaming several at once is not offered. **Unused companies**
below the list shows companies without documents and deletes them one by one after a confirmation. On wide screens, a
citation opens in a large panel over the workspace. Smaller screens open the full source view.

For SEC imports, **Document details** shows the filing day as recorded and
the acceptance time in US Eastern time (ET), alongside the UTC capture date.
Omit unknown dates on these filings. Show publication and public availability
only when independently recorded. Manual uploads keep their existing date fields.

**Update status** filters the document list independently of **Processing status**.
Open **Edit document info → Processing versions** to compare active and target settings.
A pending replacement can coexist with an older active output. After a processing status
transition, refresh the list for a new comparison. The panel never triggers reprocessing.

For a searchable PDF, **Preview PDF embedding cost** requests a free estimate
for that active run. It shows the projected chunk count, embedding batches and
conservative first-pass and retry costs against the remaining monthly budget.
The preview uses saved text and never reserves funds. The shared PDF layout
is experimental. The target column still describes the current runtime.

**New document → SEC EDGAR** checks the local API only while that source is open.
Closing the panel or switching sources cancels the check. Returning or choosing **Check again**
reads fresh limits. Hover over or focus the information icon next to **Company filings**
to see supported formats, import limits and the indexing notice. A disabled route, browse-only configuration, unavailable delivery and
a failed check have separate messages. Opening the panel does not contact EDGAR. When
discovery is available, submit a ticker, company name or CIK and choose an issuer from up
to 20 matches. The local API owns SEC access. Selecting the issuer requests 25 filings.
Filter by any combination of the five supported forms and inclusive filing dates.
**All forms** is active by default and clears only the form selection. Apply changes to start a fresh search.
**Load more filings** requests a normal next page. **Continue search** resumes interrupted
history, even if the last response was empty. Restart an expired search with the same filters.
Expand **Documents** to read an individual filing index. Alternatively, select
**EX-99.1**, **EX-99.2** or both to see matching attachments directly. This checks
indexes sequentially for up to 25 eligible filings at a time within the loaded results.
Use **Check next 25 filings** for further loaded filings, or **Load more filings**
to extend the search. Deselect both exhibit types to show all document types.

A green check means **Already in archive**. A separate **Processing failed** warning
means the original is saved but processing failed. After opening an index, collapse
it to see the imported count. **Hide imported documents** below **Apply filters**
also checks unopened indexes in batches of 25 and shows only remaining matches. Clear this option and
deselect both exhibits to stop scanning. Filtering preserves the draft and
reuses loaded indexes. After import, **Choose more documents** starts fresh.
Use **Apply filters** to refresh cached status after changes elsewhere.
In ready mode select eligible
primary reports and exhibits independently. **Selected documents** lists the draft in
selection order across companies, filters and pages. Remove individual entries or clear
the draft there. Closing the panel or switching sources discards this unsubmitted draft.
Browsing does not submit imports, refresh the archive or change the research scope.
**Review import** opens the ordered list without submitting it. **Edit selection**
returns to the draft. **Confirm import** checks readiness and limits again before
submitting. After an uncertain response, **Retry confirmation** sends the same
request ID and document order. The page keeps this pending request or the accepted
import ID across panel closes and source changes. A full reload clears page memory.
An accepted job continues on the server and may still fail individual file checks.
**Import progress** counts newly saved, already archived and failed files as settled.
**Searchable** counts only saved or existing versions that finished processing.
While the panel is open, it tracks both stages and shows scheduled retries in UTC.
Closing it stops updates. Reopening it reads the accepted job again. After a read
error, **Refresh status** resumes tracking without resubmitting the import.
Each open progress view refreshes the catalog when the set of saved versions or
their processing states changes. Unchanged snapshots and updated retry times
cause no extra catalog reads. Reopening an import checks for captures that
finished while the panel was closed.

Open **Recent imports** to find up to 20 jobs after a reload, with active jobs first.
Select a job to read current file outcomes. **Back to recent imports** updates the list.
**Back to import** returns to the current draft, pending confirmation or accepted job.
History reads also work in browse-only mode and while delivery is unavailable.
When delivery is ready, check eligible failed files and choose **Retry selected**.
The client rechecks delivery and the complete selection before submitting positions.
Each file has one manual attempt. After an uncertain response the panel reads status
again and leaves any further action to the user.
See the [SEC implementation plan](../../../../docs/17-sec-edgar-implementation-plan.md).

Desktop uses independent, collapsible document and filter sidebars. Drag the right edge
of the document sidebar to change its width. A double click restores the default. The
browser keeps the width. The Documents
heading, toolbar, **Clear selection** and **Hide unselected** stay visible while
the list scrolls. Without a selection, Clear selection, company editing and deletion
stay visible and disabled. Confirmation and status messages scroll with the list.
On narrow screens
the same controls open in drawers. The question and current result remain mounted while
viewing a document. A PDF or pasted-text title opens its saved version in the center.
Its menu offers a separate tab and a central editor for category, attribution and companies.
An HTML title opens document details directly, including the [reading view](#sec-reading-view) for searchable filings. The sidebar labels the format and hides
original-file actions. The **SEC HTML** list filter is available when the API advertises
it, independently of the current page contents. This does not enable HTML uploads.
The local import overlay supports **Search archive** and deletion. The additional
[chat overlay](../../../../docs/development.md#local-sec-html-chat) advertises
`html_chat_enabled: true` for HTML entries. Only searchable entries with this flag
can be focused or selected for chat. Mixed selections with an archive-only item
block submission until the user changes the scope. Context and source lists display
escaped HTML passages without original-file links.

For a searchable HTML chat source, **Preview reprocessing** opens a free
metadata check in document details. It shows the current block counts and
remaining monthly budget. A search update can exclude standard sections even
if the parser version is unchanged. Only **Confirm reprocessing** queues an upgrade
and may incur embedding costs. The current text stays searchable during
indexing. Reopen the preview to check an outstanding job. The client
reads status after uncertain delivery and never resends automatically.

The [archive scope reducer](./archive-scope.ts) owns applied filters, explicit selection,
focus and the manual visibility preference. The document list, checkboxes, focus
eligibility and research and deletion IDs derive from this state. Picker drafts are
local. The server applies the catalog filters before pagination.

**Hide unselected** hides unchecked rows and empty groups without changing the research
scope. While the scope is All, any company, author or username filter automatically
checks selectable matches and turns **Hide unselected** on by default. Uncheck it to
browse other sources without changing the research filters. After the filtered pages,
the catalog loads additional pages with the same date and list filters. Documents
outside the source filters can be opened but cannot be selected or focused. Changing
the company, author or username selection restores the automatic default. Clearing
the last source filter or switching to explicit selection restores the manual preference.
Dates and list-only filters do not automatically check documents. Resetting context or
opening a chat clears the manual preference. Restored source filters follow the same
rules as newly applied ones. Automatic checks do not enable deletion or send explicit
document IDs. Unchecking an active company group removes that company from the
picker and the research filters. Other company and attribution filters remain active.
Reports shared with a remaining selected company still appear under that company.
When the last company is removed and no other source filters remain, the scope returns
to all documents within the applied date bounds.

Unchecking individual documents or other groups loads remaining pages and switches
to an explicit selection of the remaining selectable matches, subject to the
100-document limit. A company loses its checkmark when its last selected document
is removed. Narrowing the filters revalidates any remaining explicit selection by
document ID and version before submission. Choose All again to return to the filter-based selection.

The checkbox beside a group arrow selects or clears all selectable documents in that
filtered group without opening it. A dash indicates a partial selection. Selecting a
group loads remaining catalog pages first. A failed page or a selection exceeding
100 unique documents leaves the previous selection intact. Shared documents have one
selection across groups. Use individual checkboxes to refine the selection and stars
to prioritize up to three documents within the search scope. The right sidebar shows read-only titles. Expand the
selected count to review the selection without changing it. The focus list appears only
when at least one document is starred. Conflicting selections block submission.
Chips above the question show dates, document selection and focus. **Reset context** clears the company,
dates, author, explicit selection and focus while retaining the draft and model settings.
Company and author suggestions match prefixes of names, tickers or handles. Choosing a
suggestion clears the search text. Company and attribution selections appear as checkmarks
only in the open picker. Choose a checked option to remove it or use the field's clear
button to remove all choices for that field. Each picker accepts up to
20 selections. A document matches if any selected company, author or username matches.
Explicit document selections and publication dates narrow this scope further.
Changing a filter clears the document selection.
**Publication date** sits below **Author / Username**. Use the checkmark to the right
of the date fields to apply a start day, an end day, or both to the list and new questions. The bounds are inclusive UTC days and combine with any selected company. Applying
or clearing the dates clears the explicit document selection.
The **Author / Username** filter selects exact names and handles from the active catalog. It
combines with the company and publication filters across the document list, discovery, and
research.
The right sidebar places **Document category** and **Source format** above **Company** and
**Processing status** at the bottom. These three list filters combine with company and
publication filters before pagination. To research a subset shown by these list filters,
select the documents explicitly. Changing any list filter clears the selection
while preserving explicit selection mode.
**Search archive** starts with a centered search field. After submission the controls stay
above the independently scrolling results. **Keyword** finds companies by ticker, documents
by title and indexed passages. Use quotes for a phrase. **All**, **Companies**, **Documents**
and **Passages** filter the returned matches locally. Counts describe the returned items.
A plus sign indicates additional passages. Keyword and hybrid results highlight literal
query terms. **Show more** expands long passages without another search.

Selecting a company applies its filter. Filter changes preserve the query and clear stale
results. A PDF or pasted-text title opens the authorized original in the center column at the matching PDF
page when available. **Back to results** restores the list and keyboard focus.
**Open original** opens a separate full view. Company labels use matching document versions
already available in the catalog. SEC HTML results display plain titles and escaped
passage text. They provide no original-file links, even outside the loaded catalog pages.
**Semantic** searches for passages by meaning. **Hybrid** combines keyword and semantic passage
ranks using reciprocal rank fusion (RRF). Both use the configured embedding provider under the
shared workspace budget. **Keyword** and **Hybrid** default to **Weighted OR** and also offer
**Simple OR** and **Websearch** under **Search settings**. All three modes run without answer
generation. Changing modes preserves the query and clears the previous results. Provider
unavailability and budget exhaustion leave keyword search available.
**Company (optional)** on Upload PDF and Paste text shares the SEC picker with
Edit companies. Search SEC sends only the search term and result limit to the
archive API. Choose an issuer by listing and CIK. A remembered group is selected
immediately. When editing one or more documents, clicking an unambiguous
SEC result also selects it immediately. Review the selected name, ticker and
CIK before saving. For ambiguous choices or new links during upload, review
the group and use **Add company**. Importing or saving commits the reviewed link. Remove a choice
before submission to discard it. For uploads, single edits and bulk edits, expand
**Find or create a local company** below the SEC search to use local search or
manual entry. Selected companies stay visible when collapsed. Manual creation
adds the company to the local catalog immediately.
Up to 20 companies can be selected in total. Authors and usernames are independent.

The sidebar groups the loaded catalog pages by assigned company, including its ticker when
available. A document with several company assignments appears under each company and shares one
selection. Unassigned documents are grouped by username or author name, with an **Other sources**
group for documents without attribution. Groups start collapsed and can be expanded individually.
Loading more pages preserves the open state of existing groups.
Counts reflect the loaded catalog pages.

The pencil beside Refresh opens **Edit companies** for 1–100 checked documents
after the list has loaded. Each current company shows how many selected documents
link to it. Use × to remove a company wherever it is linked. Selecting a company
adds it to all checked documents. Keep existing entries to retain their links.
Use **Undo removals** to restore removed links before saving. Every selected
document must have at least one company when saving. One request applies the
changes, then reloads the catalog. Empty groups disappear from the sidebar.
After an uncertain response, refresh before trying again.

**Search scope** comes first in the right sidebar, followed by category, format, company,
publication date, author, optional focus documents and processing status. **Search settings** beside submit opens the available research
search modes and keyword strategies. **Search settings** and **Follow-ups** appear neutral
at their defaults. Each button turns green when its settings differ from the defaults.
Research opens in a new chat. **Chats → New chat**
starts another local draft. The first accepted request creates the saved conversation.
Unsent regular drafts survive chat switches in memory until reload. Opening
history fetches saved turns without submitting research. Only validated statements have
citation links. Exported prompts and sources-only results are not regenerated on reopen.
If the connection fails before admission is confirmed, retrying an unchanged follow-up
in the open chat resends the original payload and submission key. The server checks for
an existing turn before validating the preview against the current conversation.

The hat-and-glasses button beside **New chat** in the **Chats** sidebar starts a separate
**Incognito chat**. The center header shows the icon only while incognito is active.
Click it to leave. Leaving the chat or reloading discards its draft and transcript.
Changing the search scope keeps the last submitted incognito question visible while
hiding its result until the original scope is restored.
Temporary follow-ups can send up to three linked rounds of questions, searches and
validated statements to the resolver and answer endpoint. Research uses `incognito: true`
without a conversation ID, including for prompt export and sources only. A failed
temporary request never retries as a saved turn. See [retention limits](../../../../docs/04-security-and-operations.md#incognito-research).

**Follow-ups** defaults to **AI-assisted** in new and reopened chats. Select **Standard**
to review a rule-based interpretation before searching or **Off** for an independent question. **AI-assisted** submits
resolved follow-ups automatically and allows one potentially billed Luna rewrite for
eligible ambiguous references. Saved chats derive the same bounded context on the server. Luna interprets the wording without a second semantic check.
The draft stays editable if no rewrite is available. The clarification explains whether
the preview skipped AI, the attempt was unavailable, Luna returned no usable proposal,
or the output failed safety or format checks.

The composer omits routine follow-up status. If saved filters cannot be restored, a warning
offers **Reset context** before another question can be sent.

Hover over or focus the information icon after a rephrased question to see the search
interpretation. **Edit question** copies it to the composer without sending it. The icon
also appears in saved chats. It covers both rule-based and AI-assisted interpretations.

The **Result** selector beside submit shows both model controls
for validated answers, only the answer model for prompt export, and neither for sources only.
**Search mode** defaults to **Luna pointwise** when the API enables Luna reranking
and **Standard** otherwise. Pointwise reranking can incur additional model charges.
Other available modes can include **Automatic**, query decomposition and listwise Luna reranking.
Automatic lets the backend decide whether to add targeted searches.

New chats open with an empty question field and no suggested prompts. Progress, validated
results, and safe failures remain in the main area. Numbered buttons after a statement
expand the corresponding quotation in a shared list below the answer. The list counts
passage groups, including distinct citations to the same document. Conflicting or
unavailable evidence opens the list automatically. Citations display the source title
and locator with an expandable exact quotation. On wide screens a citation opens
the verified original beside the answer, with a link to its full view. For PDFs, the preview
opens at the cited page and the quotation stays with the answer. On narrow screens the citation
opens the full view directly. Both views use the same PDF page and text-anchor checks.
An **Unverified statement** line with a warning sign appears above each unsupported claim, which
keeps its original position. Expanding it shows the reason and the reviewed excerpts below the
claim. Only confirmed statements receive numbered citations.
Mixed results show **Partially verified answer**. Reopening a saved chat restores the
warnings in proposal order when the original passages are still available and unchanged.
Warnings never enter follow-up context. Incognito keeps them only for the open chat.
Other evidence failures retain the failure card. **Research details** shows retrieved context.

**Ask the archive** checks the question for reviewed spelling errors before starting research.
**Did you mean?** highlights changed words above the composer while the original question
stays in the input. **Accept correction** or **Use original** continues with the selected
wording, including follow-up review when needed. Editing the question clears the suggestion.
**Dismiss spelling suggestion** returns focus to the input without submitting the question.
A missing, invalid, or timed-out preview allows the original question to proceed.

Answer, prompt export, and sources only use the same comparison to decide whether the
current result still matches the form. It ignores surrounding question whitespace and
treats omitted and empty focus lists as equivalent. Changing the focus set invalidates
the current result. Chat requests still send an explicit empty list to clear prior focus.

The result shows the generation model, tokens and estimated USD cost when available.
Select the clock beside the per-answer usage to expand **Processing time**.
It lists recorded operations and the time spent preparing and checking the
result. Parallel requests count once. Earlier answers use the same display
when their records are complete. A missing breakdown leaves the clock hidden.
The chat-wide total remains a cost summary.

Hover over or focus a price to inspect the operation breakdown, including any follow-up
rewrite. Pinecone is excluded. **Chat total** beside the composer adds visible turns once
per research request ID, including the latest result before the history refresh. Incognito
totals live only in memory. Missing measurements mark the total as partial. A report
with no provider calls recorded contributes nothing and does not mark the total as
partial. If every report has this status, the chat total is hidden. Conservative
reservations remain separate from the measured estimate.
See [usage contracts](../../../../docs/11-m1-contracts.md) for attribution rules.

```mermaid
flowchart TD
    PAGE[Home page] --> WORKSPACE[ResearchWorkspace]
    SIDEBAR --> NEW[New document]
    NEW --> IMPORT[Collapsible DocumentWorkflow]
    IMPORT -->|Capture and processing changes| CATALOG[Refresh scoped catalog]
    WORKSPACE --> ARCHIVE[ArchiveResearch]
    ARCHIVE --> SIDEBAR[Collapsible document selection and deletion]
    ARCHIVE --> RESEARCH[Scope, question, progress, and validated answer]
    SIDEBAR -->|Explicit selected IDs| RESEARCH
    RESEARCH --> MODELS[Independent model choices beside submit]
    RESEARCH --> DETAILS[Collapsed research details]
    DETAILS --> CONTEXT[Retrieved context]
    RESEARCH --> FAILURE[Safe failure card]
    FAILURE --> DIAGNOSTIC[Expanded rejection details when supplied]
```

Deterministic tests cover copy, contracts, and state transitions. The Playwright suite includes
workspace visibility, draft/model retention, focus, and responsive-layout assertions; running it
and confirming a production build are separate verification steps, not implied by static checks.

## Capture and processing flow

```mermaid
flowchart LR
    USER[User chooses source type] --> FORM[DocumentWorkflow]
    FORM -->|SEC EDGAR| LIMITS[Read local SEC availability]
    LIMITS -->|Submit query| COMPANY[Company matches]
    COMPANY -->|Choose issuer| FILINGS[Filtered filing history]
    FORM -->|PDF multipart| PDF[PDF capture endpoint]
    FORM -->|Text JSON| TEXT[Pasted-text capture endpoint]
    PDF --> ACCEPTED[DocumentAccepted]
    TEXT --> ACCEPTED
    ACCEPTED --> QUEUE[Processing task dispatch]
    QUEUE --> WORKER[Celery worker]
    WORKER --> RUNNER[Isolated parser runner]
    FORM --> POLL[Poll processing status]
    RUNNER --> STATUS[Canonical ProcessingRun state]
    STATUS --> POLL
    POLL --> LEXICAL[LEXICAL_READY]
    LEXICAL --> INDEXING[INDEXING]
    INDEXING --> SEARCHABLE[SEARCHABLE]
    SEARCHABLE --> READY[Ready for research]
```

Both capture responses supply the same processing status URL and canonical identifiers. The browser
never starts parsing inside the API process. Each capture endpoint commits the canonical `CAPTURED`
run and publishes its task to Celery, and the component polls the workspace-scoped status endpoint
until the run reaches `SEARCHABLE` or `FAILED`. Both `LEXICAL_READY` and `INDEXING` remain active
M1 states and therefore continue polling without offering the new document as a research filter.
Manual refresh and polling share one in-flight request per upload. Starting another upload cancels
the previous timer and request. Late results and errors are ignored. A status update must match
both the accepted processing run and document version.
The worker invokes the isolated parser runner through protocol v2 while the historical protocol-v1
PDF path remains a backend regression contract.

The publication-date input defaults to the user's current local calendar day after browser
hydration, rather than a frozen fixture or build date. An explicit edit, including clearing the
optional field, takes precedence over the default. PDF and pasted-text imports use the same value;
the existing UTC-midnight transport convention remains unchanged. This is an editable convenience,
not an inferred publication date or a change to an already stored source.

All network access goes through `src/lib/api/client.ts`. Raw exceptions are not rendered. The
component displays only safe API messages or a generic local failure message, and active requests
are aborted when their component lifecycle ends.

## Research state flow

```mermaid
flowchart LR
    START[RUNNING session] --> EVENT[Validated SSE event]
    EVENT --> CONTEXT[Retain research.context passages]
    CONTEXT --> PANEL[Collapsed RetrievalContext panel]
    EVENT --> STATEMENT[Add unique statement]
    STATEMENT --> CITATION[Attach ordered citation reference]
    CITATION --> COMPLETE{Terminal event}
    COMPLETE -->|answer.completed and every statement cited| RESULT[COMPLETED]
    COMPLETE -->|answer.insufficient and no statements| EMPTY[INSUFFICIENT]
    COMPLETE -->|research.failed and no statements| FAILED[FAILED]
    EVENT -->|wrong request, order, or relationship| REJECT[ResearchSequenceError]
```

`research-session.ts` has no React or network dependency. It keeps streamed events tied to one
research request, rejects duplicate or out-of-order relationships, and refuses to complete an answer
whose statement has no citation. An answer session rejects `research.prompt_export` and
`research.sources` events; an output session (see [Output modes](#output-modes)) accepts only
retrieval progress and its own terminal event. Resolving a citation remains a separate authorized API call; only
then does `attachCitationSource` add the exact source location to the completed UI state.

Saved answers reuse the live citation buttons, grouped quotations and original preview.
`history-evidence.tsx` resolves missing spans when the answer enters the viewport and
cancels outstanding reads on unmount. Reopening a chat never submits a research request.
Only live results retain retrieval ranks and focus labels.

The workflow hides the result, context, and preview while the question, selected document IDs,
company, publication dates, source attribution, answer model, evidence-check model, search mode,
or keyword strategy differ from the submitted request. Restoring those inputs shows the last
result again without submitting another request. Document order does not affect the comparison.

The workflow resolves each distinct span once per attempt, with up to four concurrent reads and a 15-second timeout per
read. The returned span ID and viewer path must match the requested ID. A failed read leaves the
validated statements and other citations visible. **Retry missing sources** requests only unresolved
spans for the same answer without repeating retrieval or generation.

The research question starts empty and has no fixture-example buttons. Each resolved citation in
a validated answer shows the authorized document-version title, its UTC publication date, and the
PDF page or text character range. When present, the citation event's retrieval rank appears below
the location. Grouped citations list the distinct positions they cite in the final answer context.
The date is the publication date selected when importing the
source, not the upload timestamp; missing dates are labeled "Publication date unknown". These
fields come from the evidence endpoint rather than the current catalog page.

The UI groups six actual progress events into four stable, English display steps:

| Display step                                  | Backend stages                            |
| --------------------------------------------- | ----------------------------------------- |
| Preparing the question for search             | `EMBEDDING_QUESTION`                      |
| Finding relevant passages                     | `SEARCHING_SOURCES`, `SELECTING_PASSAGES` |
| Drafting an answer from the selected passages | `GENERATING_ANSWER`                       |
| Checking the answer and its evidence          | `VALIDATING_EVIDENCE`, `SAVING_RESULT`    |

The steps appear immediately, including on the first turn in a new chat. A reopened
running turn without a live event stream shows pending steps until refreshed.
A step is active or complete only after its corresponding event arrives; no percentage or timed
animation implies unobserved progress. The credential-free lexical path omits the embedding step.
The answer and citations remain hidden until the terminal validated events arrive.

The independent `research.context` event exposes the bounded final passage selection before
generation. `research-session.ts` rejects duplicate, cross-request, and late context events.
`retrieval-context.tsx` shows counts, original links, page numbers, IDs, and unchanged text with
native expandable controls; source content is escaped by React, never rendered as HTML. Catalog
titles are display labels only, with an ID fallback for unloaded entries. The current selection
survives a failed or insufficient request and resets for a new question. It neither proves an
answer nor records successful provider use, and is not stored in browser persistence or logs.

An evidence rejection in the local M1.5 profile can carry `diagnostic` details.
`rejection-diagnostic.tsx` displays rejected claims, the model pair, selected excerpts, failed
rules, and each rejected statement's evidence-check reason when supplied. The session reducer requires
every excerpt range to belong to this request's selected context; the component uses Unicode
code-point slicing and React text escaping. These unvalidated claims never enter the accepted
statement/citation list and reset for a new question. The optional local diagnostics overlay
enables additional output in the API logs. [Runtime guide](../../../../docs/development.md#default-m15-source-id-research)

## Research UI flow

```mermaid
flowchart LR
    ARCHIVE[Saved archive] --> LIST[Bounded document catalog]
    LIST --> SCOPE[All eligible sources or explicit selected document IDs]
    SCOPE --> OPTIONS[Load approved model options]
    LIST --> ORIGINAL_VIEW[OriginalViewer without citation highlight]
    ORIGINAL_VIEW --> ORIGINAL
    OPTIONS -->|provider mode| CHOICES[Choose answer and support models]
    OPTIONS -->|deterministic mode| FORM[ResearchWorkflow]
    CHOICES --> FORM
    OPTIONS -->|unavailable or invalid| BLOCK[Disable research submission]
    FORM -->|all saved documents: empty document_ids| STREAM
    FORM -->|selected documents: 1 to 100 IDs| STREAM
    SCOPE -->|selected scope without IDs| BLOCK
    STREAM[Typed research event stream] --> SESSION[Research session reducer]
    SESSION -->|validated completion| IDS[Evidence span IDs]
    IDS --> RESOLVE[Authorized evidence endpoint]
    RESOLVE --> SAFE[Verified stable source path]
    RESOLVE -->|unavailable or mismatched| MISSING[Source unavailable]
    MISSING -->|retry missing sources| RESOLVE
    SAFE --> SOURCE[SourceViewer route]
    SOURCE --> ORIGINAL[Authorized immutable original]
    ORIGINAL --> LOCATOR{Locator kind}
    LOCATOR -->|PDF_PAGE| PAGE[PDF blob at stored physical page]
    LOCATOR -->|PDF_IMAGE_REGION| IMAGE[Stored page image with marked value<br/>and Read from image label]
    LOCATOR -->|TEXT_PASSAGE| TEXT[Verified exact-range highlight]
    SESSION -->|insufficient evidence| EMPTY[Explicit empty result]
    SESSION -->|evidence rejection includes diagnostics| DIAGNOSTIC[Unvalidated claims and selected excerpts]
    SESSION -->|invalid sequence| REJECT[Discard partial result]
```

`research-workspace.tsx` always mounts `ArchiveResearch`, including after a page reload with no new
upload, and keeps `DocumentWorkflow` mounted behind the import toggle. Capture and each observed
processing-state transition notify the workspace to refresh the catalog.
The sidebar uses title case for company names and preserves the recorded
spelling of a trailing Limited or Ltd. Other legal suffixes remain hidden.
A ticker-only name can share a group with one uniquely named issuer in the loaded
catalog. Distinct named companies retain separate groups even if their tickers
match. Group selection uses the underlying IDs and counts each document once.
Groups and rows always show the ticker on the right when available, even
when the company name is identical to the ticker. Group tickers start at
the same position beside right-aligned counts. The shared space fits five
letters and one digit and expands for longer combinations. Only the company
name is shortened when space is tight. Document rows use the optional SEC sidebar title
(form, exhibit if distinct, filing date) or the saved title.
The full title remains available on hover.

The catalog loads 20 entries per request. While browsing, it follows the server's
cursors sequentially in the background, even when the sidebar is full. A group's
documents can appear on non-adjacent pages. Explicit selections with unselected
documents hidden need no additional pages. Failed requests leave the loaded entries
in place and offer a retry. Filter changes and refreshes cancel pending page requests.
Titles, media, language, byte size, publication, capture, and availability dates are shown alongside
the latest processing snapshot. Unknown dates remain unknown; displayed dates use UTC.

The default scope submits `document_ids: []` to search eligible current sources in the server-derived
workspace. Checkboxes select 1–100 documents, automatically enabling selected scope. Research
requires every selected document to be `SEARCHABLE`. Queued, Text extracted, Failed, and unprocessed
documents can be selected for deletion only; Parsing and Indexing cannot be selected. Backend
admission rechecks processing eligibility as described below. Loading more preserves selection.
Hiding the document sidebar preserves the current selection and loaded pages. Scope controls and the selected count remain visible. Clicking a document title
opens its saved version. **Clear selection**, removing the selection chip and unchecking
the last document or group clear company, author and username filters and turn off
**Hide unselected**. The scope returns to **All saved documents** or all matching
documents if date bounds remain. Focus stars and list-only filters are preserved.
Choosing **Selected documents** before picking a document keeps submission disabled.
Refreshing clears selection but preserves selected scope, visibly disabling submission until the
user selects again or explicitly chooses all sources. List errors also block selected-scope
submission, never silently widening a question. Selection controls are disabled during research.
The server rechecks eligibility; neither the status snapshot nor possession of an ID authorizes use.

## Output modes

The **Result** choice selects `answer`, `prompt_export`, or `sources_only` for the next request;
changing it clears the shown result like any other scope change. The two output modes reuse the
same scope, filters, model, and search choices, and the backend builds the same research context
as for an answer, but no answer is generated and no evidence check runs.

- The session reducer accepts only retrieval progress (`GENERATING_ANSWER`, `VALIDATING_EVIDENCE`,
  and `SAVING_RESULT` are sequence errors), then exactly one `research.prompt_export` or
  `research.sources` matching the requested mode. `research.context`, statements, and citations
  are rejected. The stream guard checks every field, rank order, request ID, and usage status, and
  fails closed on anything else.
- **Export prompt** shows the chat-ready Markdown prompt and the exact API request JSON with `≈`
  token estimates (characters / 4), copy buttons, and Markdown and JSON downloads. Downloads are
  built in the browser; filenames contain only the request ID. A visible notice says that answers
  produced from the prompt outside the archive are unverified and that copying or downloading
  sends archive passages outside the application. When no request is exported, the panel says why
  (no eligible sources, or a runtime that cannot render it).
- **Sources only** lists rank, document title, page, publication date (labelled "Published", never
  a reporting period), retrieval origin, and unchanged text, with a link to the original version
  at its page. They are labelled as search hits, not confirmed evidence.
- Both show the source count, named context gaps, the skipped steps, and retrieval costs:
  recorded usage, "no provider charges recorded", or "costs unknown", never zero for unknown.

Untrusted titles and passages are rendered only as React text, never as HTML or Markdown.

## Manual company assignments

Local searches only show companies with active documents. Moving the last
document hides a group without deleting its identity or its SEC mapping.
An explicit attempt to create a duplicate name also offers empty groups for reuse.

Open **Edit companies** on a document to see its current links. Search by name or ticker and select
results across pages, or create a company with an optional ticker. **Edit company details** changes
the name or ticker from the search results. Saving an empty ticker clears it. **Save companies** replaces the
document's set with the selected companies. Use × to remove individual links. Saving requires at least one company.
On a conflicting edit, **Reload assignments** loads the latest saved selection before another save.

## Permanent local deletion

The trash button in the Documents header shows **Delete selected documents permanently**
on hover or keyboard focus, even with no selection. Escape hides the hint.
Collapsing the sidebar also hides its controls
without cancelling accepted cleanup; reopening restores its tracked status. All-source scope,
empty selection, failed catalog reads, and ongoing research disable deletion. A second explicit
confirmation lists the frozen selection and explains irreversible source/dependent-answer removal
and the backup/provider/export boundaries in ADR-0019. Cancel sends no request. Selection and
research are blocked during confirmation and deletion submission, not during background tracking
or a manual status check.

Queued (`CAPTURED`), Text extracted (`LEXICAL_READY`), Failed, and sources without a processing
snapshot can be selected for deletion, but research still requires every selected source to be
Searchable. Parsing and Indexing remain unselectable. The catalog does not expose lease details:
the backend rechecks every processing run at admission, accepts unclaimed queued work and completed
Text extracted output without a lease regardless of embedding/index configuration, and rejects the
entire batch if parsing or unfinished dense indexing is still in progress.
Even an expired lease does not prove that external work stopped. Refresh before trying a rejected
selection again; this feature does not cancel a running worker.

```mermaid
flowchart LR
    SELECT[Explicit selected documents] --> CONFIRM[Confirm frozen ID batch]
    CONFIRM -->|cancel| SELECT
    CONFIRM -->|permanent confirmation| POST[POST confirmed deletion]
    POST -->|404, 409, or 422| SELECT
    POST --> ACCEPTED[Canonical exclusion and receipts]
    POST -->|uncertain transport or server outcome| CHECK[Read scoped receipts]
    ACCEPTED --> CHECK
    CHECK -->|pending or unavailable| PENDING[Honest incomplete status]
    PENDING -->|automatic check every five seconds| CHECK
    PENDING -->|five-minute tracking deadline| PAUSED[Show stopped updates and possibly stale count]
    PAUSED -->|manual check and resume tracking| CHECK
    PENDING -->|manual check| CHECK
    PENDING -->|explicit retry same IDs| POST
    CHECK -->|every receipt completed| DONE[Show completed cleanup]
```

The workspace hides search and research results while deletion is in progress. A definitive
rejection (404, 409, or 422) preserves the selection, question, and results for their original
scope. Acceptance, an uncertain outcome, or newly discovered receipts during a retry clear
the previous results and refresh the catalog once before unlocking the workspace.
The new chat starts with an empty **Selected documents** scope. Select documents again
or explicitly choose **All saved documents** before submitting another question.
`202` and successful publication never imply cleanup completion.
After submission, one status-read round runs before releasing the submission lock. Unfinished
batches then receive background checks with five seconds between rounds for up to five minutes.
The monotonic tracking budget includes read latency, and its cancellation signal also bounds
in-flight reads. Each read round has a shared ten-second deadline and at most five concurrent
reads; the submission timeout is fifteen seconds. Completed receipts are not reread. Background
tracking never submits a deletion request or invalidates a newly displayed research answer.
When tracking stops, the UI explicitly warns that the count may be stale and that accepted worker
cleanup continues independently. A manual check or explicit retry cancels the previous tracking
loop before reading; an unfinished result starts a fresh bounded tracking period.
Timeouts and missing receipts preserve the last confirmed snapshots rather than reporting success
or silently repeating the POST. Page unmount cancels both foreground and background requests.
An explicit retry checks status first, then resubmits only the same confirmed IDs if needed.
The backend remains authoritative and idempotent.

Tracking is page-local: reload does not cancel worker cleanup, but the UI does not yet rediscover
earlier batches. This limitation is shown before confirmation and while cleanup is pending.
The durable receipt endpoint survives deletion; broader delivery and reconciliation remain M2
work. A pending batch stays visible until confirmed complete rather than being silently dismissed.
Usage accounting, exported copies, provider-held copies, and backups are not claimed erased.

In provider mode, the form independently selects the answer and evidence-check models from the
backend-advertised choices. Both initially select GPT-6 Luna when available. Each selector falls
back to its first offered model if Luna is unavailable. In deterministic mode, the paid-model controls are absent. An unavailable or invalid
choices response disables submission. The UI never treats streamed partial text as a usable answer.
After a validated terminal event, each unique evidence span is resolved through the
workspace-scoped API. The resulting viewer URL must still pass the frontend's stable local
source-path check before it becomes an original-source link. The discriminated locator renders
either the PDF page or the one-based visible text range without inventing pages for text. This
avoids trusting an arbitrary URL returned over the network and keeps exact source text separate
from the streamed answer contract.

For SEC HTML, the optional `sec_source` field identifies the retained answer or the
`incognito` mode. Both preview and full view recheck the [typed SEC window](../../../../docs/17-sec-edgar-implementation-plan.md#79--typed-sec-citation-view).
The UI builds `/answers/{answerId}/sources/{evidenceSpanId}` locally, using
`incognito` and the temporary reference for private citations. Only the cited block
can contain a highlight. Adjacent blocks, gaps and document-wide omission counts
are separate. Render all strings as text and never request an HTML original.
The production API remains gated.

The stable `/sources/{evidence_span_id}` page resolves the evidence span again and requires the API
to confirm that exact opaque route. It then loads the original through the authorized same-origin
endpoint. PDF bytes are exposed only through a short-lived browser object URL with the stored
physical page fragment. Pasted text is split with `Array.from`, so supplementary-plane characters
count as one Unicode code point just as they do in Python. The stored range must reproduce
`exact_text` and its SHA-256 checksum before the viewer renders the original with only that range
inside a `<mark>` element. Unknown media, mismatched routes, invalid ranges, and changed text fail
closed without rendering source content.

The separate `/documents/{document_id}/versions/{document_version_id}` page opens an original
without needing a question or citation. It uses the same authorized, integrity-checking original
endpoint. PDFs use a revocable object URL and offer a separate-tab fallback; text is rendered as
escaped plain text, preserving whitespace. It has no evidence highlight and explicitly distinguishes
the complete original from a validated cited passage. Neither viewer exposes storage URLs or keys.

### SEC reading view

Choose **Open reading view** in document details for the current text or in a
saved or temporary SEC excerpt for the cited text. **Beginning** loads earlier
pages. **Jump to citation** clears the search and restores the precise highlight.
Scroll down to load more text. Escape closes the reader.

**Show standard sections** appears when a loaded page contains recognized
footer text. It reveals company descriptions, contact details and legal
notices without changing the index. A cited paragraph stays visible.
**Find in document** loads the remaining text and searches visible sections locally. Use Enter
or Shift+Enter to cycle through literal, case-insensitive matches. A phrase
can span parts of a split paragraph but cannot cross separate paragraphs,
table cells or withheld ranges. Hover over a cell to see its physical coordinates.
Gap notices count withheld blocks. The image count covers the document as
a whole. The reader never renders the source HTML or downloads its images.

The reader treats each passage and list item separately. In items of at least
700 characters, indentation ends before a press release dateline or, if none
is found, after the first complete sentence. Shorter items stay intact.
Long prose breaks at sentence boundaries, keeping separator spaces on the
preceding line. A title immediately after a visible Exhibit 99.x label can
include company suffixes, amounts and percentages and span up to 240 characters.
These are visual hints. A highlight crossing a visual break retains every
character of the original selection.

Tables can scroll horizontally. After pages are joined, two or more numeric
rows with a unique most common value count define a display grid. Year headings
do not vote. Cell 1 is reserved for the row label. Standalone signs can share a
display cell with a value, but search and citations keep the source cells
separate. Only complete rows with exactly the expected count are aligned.
Other rows span the table, and ambiguous tables stay in reading order as text.
This count-based layout implies no financial relationship between headings,
periods and values. It cannot reconstruct missing row or column spans.
