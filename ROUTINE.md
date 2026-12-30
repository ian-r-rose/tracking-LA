# Routine

Instructions for the scheduled Claude Code routine that keeps `data/` up to date.

## 1. Fetched data

The **Fetch** GitHub workflow (`.github/workflows/fetch.yml`) fetches agendas, follows capital projects (`tracking-la projects`: BOE's project reports and the Board of Public Works items naming their Work Orders, into `data/projects/`), and records outcomes from journals and minutes, then commits them as `Fetch YYYY-MM-DD`. It runs daily in the early morning (02:17 and 06:43 UTC), hours before this routine. It runs there because this routine's sandbox can't reach some City sites. Don't run `tracking-la fetch`, `tracking-la projects` or `tracking-la outcomes` here; the one fetch this routine also does itself is Council Files, below. If `uv run` hangs (it can, reaching for the package index from this sandbox), use `uv run --offline`.

Check the Fetch commits since the last `Digest` commit (`git log --format='%h %s%n%b' <last digest commit>..HEAD`). If none of them changed `data/agendas.json` in the last two days (`git log -1 --format=%ci -- data/agendas.json`), no agendas have been fetched at all, even if there are Fetch commits: say so at the top of the intro instead of only that there's nothing new. `data/health.json` lists the sources failing now and the day each started (`uv run tracking-la health` prints it as a table; it prints nothing when all is well). Name each of them in the digest's intro with that day, e.g. "Library Commission agendas couldn't be read from lapl.org since Nov 24"; a source that failed once and then succeeded isn't in it and doesn't need a mention. A `failed:` line ending "(failing since <date>)" is one of those, already known. If there's no Fetch commit from today, the workflow either failed or found nothing new; mention it in your final summary. An `empty:` line means an agenda produced no items, which can be a changed agenda format; mention those in your final summary too, not in the digest. A `pending:` line means the Zoo's Animal Updates report wasn't on lazoo.org yet, or lazoo.org refused the fetch; later fetches retry it, so mention it in your final summary only if it has repeated for a week. A `fallback:` line means Rec & Parks' or the Library's site refused the fetch and its agendas came from ens.lacity.org, without minutes, extra documents or exhibit links; mention it in your final summary.

### Council Files

Council's decisions on committee items, and report backs, come from each Council File's page in the City Clerk's Legislative Management System (lms.lacity.gov). Its firewall challenges most requests from the Fetch workflow and from here, so both try, and whichever gets through records the data. Read those pages before anything else touches `data/`:

```
uv run tracking-la council-files
```

It needs `pdftotext`; if that's missing, install it first (`apt-get install -y poppler-utils`). Run the command once. Then commit whatever it changed under `data/` as `Fetch YYYY-MM-DD (Council Files)`, with its `failed:` and `challenged:` lines in the commit body, before going on: `tracking-la check` compares against the last commit, so fetched data has to be committed before you edit anything.

If it prints a `challenged:` line (or, once no run has got through for a week, a `failed:` line saying the firewall challenged the fetch), the pages weren't read and what's recorded stands. Don't run it again, and don't try to reach the LMS any other way (another tool, another User-Agent, a browser). Go on with the digest and say in its intro that Council decisions and report backs may be out of date. Other `failed:` lines (a document that couldn't be downloaded, a page that isn't a Council File page) go in your final summary.

## 2. Extract (Haiku subagents)

Always do this step, even for a single item: `score` lists only extracted items, so an item skipped here is never considered for a digest. Find item files under `data/items/` that have no `summary` field, leaving out those with a `follows` field (a full Council item on a committee item's Council File): they take the committee item's extraction. Split them into batches of about 15 and give each batch to a subagent running `haiku`, with the instructions below.

> For each item JSON file listed, read the `text` field and add these fields to the file. Leave every existing field unchanged and keep the file valid JSON (2-space indent).
>
> - `summary`: one or two plain sentences on what is being decided, for a resident skimming a digest. Name the place and the action, e.g. "Zone change to allow eight small-lot homes replacing a single-family house at 9247 N Wakefield Ave in North Hills." No case numbers or code citations. Write it in your own words; don't copy the agenda's opening. Agenda items often start with boilerplate: environmental findings ("Categorical Exemption from CEQA pursuant to ..."), "CONTINUED FROM <date>", "report relative to", Council File and district numbers, and "Fiscal/Community Impact Statement" lines. Skip all of that and find what's actually being decided, often well into the text. For example, an item opening "Categorical Exemption from the California Environmental Quality Act (CEQA) ...; and an appeal filed by ... from the determination of the HAPC in approving a Zone Variance ... for the continuation and rehabilitation of an existing 736 square-foot historic cafe" is summarized "Neighbors' appeal of zone variances letting a 736 sq ft historic cafe in a single-family zone keep operating and serve beer and wine."
> - `topics`: one or more of `parks`, `transportation`, `land_use`, `housing`, `environment`, `budget`, `public_safety`, `zoo_animals`, `other`. Use `land_use` for zoning, entitlements, permits and historic designations. Add `housing` when the item creates or removes housing units. Add `parks` whenever a *public* park, plaza, trail or other public open space is involved, even if the item is mainly about zoning or historic status. A project's own private open space (courtyards, roof decks, "open space" required by code) doesn't count. Add `transportation` only when the item changes public streets, sidewalks, bike lanes or transit (e.g. street vacations, new private streets, transit facilities), or when transportation is central to the item. A project's own parking or bicycle-parking counts, including parking reductions, don't count. Add `zoo_animals` when animals arrive at, leave or are born at the LA Zoo, or an animal exhibit opens, closes or changes (the Zoo Commission's Animal Updates report always gets it).
> - `locations`: a list of `{"text": ...}` objects, one per distinct site in the item: street addresses (one entry per site, choosing a single representative address for a range such as "4127 – 4129 E Supreme Ct"), intersections, or named places like parks. Write addresses as they would be geocoded: "16300 Foothill Blvd, Los Angeles, CA". For a street segment ("Avalon Blvd from Martin Luther King Jr Blvd to 56th St"), give one intersection at each end ("Avalon Blvd & 56th St, Los Angeles, CA"). For a park or other named facility, give its name as written ("Sycamore Grove Park"). Leave the list empty for citywide items or items that list only council districts.
> - `details`: an object with whatever of these the item states: `case_numbers` (list), `council_district` (integer), `plan_area` (string), `applicant` (string), `action` (short phrase, e.g. "appeal of Zoning Administrator approval", "contract award"), `amount` (dollar figure as written, e.g. "$6,844,197"), `bureau` (Public Works bureau, if named), `council_file` (Council File number, e.g. "25-0843"). Leave out anything not stated.
>
> Don't make up information. Use only what the item text says.
>
> Don't run any git commands, and don't edit any file other than the item files listed.

Then run `uv run tracking-la carry`, which gives each item with `follows` the extraction of the item it follows, and `uv run tracking-la check`. Check must pass before you continue. Agents sometimes report success after writing malformed files, so fix any file it flags (by hand, or by sending it back to a subagent). If it flags fetched data instead (a report-back record the Fetch workflow changed, or scraper-owned fields), don't edit those fields and don't skip the digest: a skipped digest means Ian hears nothing. Write and commit the digest anyway, leaving out what the bad data affects (e.g. the Report backs section), and start it with a one-line note naming the problem and the Fetch commit that caused it.

### Report backs

Find files under `data/report-backs/` that have a non-empty `motion` field and no `requests` field. Split them into batches of about 20 and give each batch to a subagent running `haiku`, with these instructions:

> Each JSON file listed holds the operative part of a City Council motion (`motion`). Add a `requests` field listing every instruction in it for a City department, office or agency to report back to Council: to study, analyze, assess or look into something and report, present or provide recommendations. Leave every existing field unchanged and keep the file valid JSON (2-space indent).
>
> Each request is an object:
> - `departments`: the department(s) asked to report, lead first, named as the City names them in full ("Department of Transportation", "Bureau of Sanitation", "Bureau of Engineering", "Bureau of Street Services", "Bureau of Street Lighting", "Department of City Planning", "Department of Recreation and Parks", "Los Angeles Housing Department", "Department of Building and Safety", "Department of Water and Power", "City Administrative Officer", "Chief Legislative Analyst", "City Attorney", "Fire Department", "Police Department", "General Services Department", ...). Leave out departments only "assisting" or "in coordination with".
> - `asks`: one plain sentence on what they're asked to report on, for a resident skimming a table, e.g. "Options to fund street lights in areas with outages from copper wire theft."
> - `deadline`: the number of days if the motion gives one ("within 30 days" → 30), a date as "YYYY-MM-DD" if it gives a date, otherwise null.
>
> Several instructions to the same department(s) with the same deadline can be one request. Requests to prepare or present an ordinance, resolution or contract aren't report backs; leave them out, as well as instructions to take an action (install signs, transfer funds, rename a park). If the motion asks for no report back, write `"requests": []`. If `motion` is unreadable (a bad scan), write `"requests": []` and `"unreadable": true`.
>
> Don't make up information. Use only what the motion says. Don't run any git commands, and don't edit any file other than the files listed.

Run `uv run tracking-la check` again afterwards.

Then check the candidate reports yourself (main model). `uv run tracking-la report-backs` ends with `to check:` lines, one per record with documents to check. In each record, a document in `documents` with an `excerpt` (the start of its text) is a candidate: it's from an asked department, or from the Mayor, who transmits many departments' reports. For each candidate not yet a key in `document_reviews`, read its excerpt against the record's `requests` and add `"<document url>": [<indexes of the requests it answers>]` to `document_reviews` (create the object if needed; indexes count from 0 in `requests`). A report answers a request when it responds to what Council asked, even partly or late; a report on something else on the same Council File (a contract, a different instruction, a transmittal of an unrelated report) answers none: write `[]`. Don't change any other field. If an excerpt is unreadable or too short to tell (a scan), look for the committee agenda item about it in `data/items/council-*` (same Council File; e.g. "Bureau of Sanitation report relative to the status of the Fats, Oil and Grease Program"); if neither says what it answers, write `[]`. Run `uv run tracking-la check` again afterwards.

## 3. Locate

```
uv run tracking-la locate
```

Geocodes new locations with the City's locator (cached in `geo/geocode-cache.json`), sets each location's `neighborhood`, and lists items in or near the neighborhoods in `config/interests.yaml`.

## 4. Digest (main model)

```
uv run tracking-la score
```

This lists every item not yet covered by a digest, one line each (score, meeting date, file, reasons for the score, summary), highest score first. Read every line: all of them are marked as covered when this digest is committed, so an item you skip here won't come back. Open the JSON files of items that might matter, and for anything that might matter, the staff reports linked in `urls`. Some sites (ens.lacity.org) can't be reached from this sandbox; work from the item text when a link fails. Metro items link many large attachments (presentations, funding tables, environmental documents): decide from the item text, and open one attachment only when you're including an item whose text doesn't say where the project is. Then decide what is worth Ian's attention. Use the score as a guide, not a cutoff: a high score can be routine (a single-family hillside home), and a low score can matter (a citywide parks policy).

**Re-running on the same day** rewrites that day's digest: `score` and `decisions` default to today's date and also list what today's digest already covered. If `data/digests/<today>.md` exists, write it again from scratch, and remove the `flag` field from items you no longer include. Publishing updates the existing issue rather than opening a new one. (`--date YYYY-MM-DD` does the same for an earlier digest.)

For each item you include, add a `flag` field to its JSON file: `{"reason": "<one sentence on why it matters to Ian>"}`. Base the reason on the item, related items in `data/` and `config/interests.yaml` (e.g. "runs through East Hollywood and Koreatown, two of the watched neighborhoods"), never on guesses about Ian's habits or plans ("a corridor Ian travels"). The same goes for the "why it matters" text in the digest.

If reviewing shows an extraction field is wrong (a misspelled street that won't geocode, a missing `parks` tag that a staff report makes obvious, a misleading summary), correct it in the item file, then rerun `uv run tracking-la locate` if you changed `locations`. Say what you corrected and why in the commit message; git history is the record. Don't change scraper-owned fields (`tracking-la check` rejects that).

Write `data/digests/YYYY-MM-DD.md` (today's date). It has two kinds of entries, grouped together by body (commission, board or other source): agenda items (from `score`) and decisions on earlier items (from `uv run tracking-la decisions`). Then a **Capital projects** section (below), then a **Report backs** section from `uv run tracking-la report-backs`: each report back that came in, with what was asked, who filed it, and how late it was if there was a deadline ("filed 98 days after its 30-day deadline"). Close the section with a link to the [table of report backs](https://ian-r-rose.github.io/tracking-LA/report-backs.html) and the pending count (and how many are overdue). Leave the section out if nothing came in.

**Capital projects** come from `uv run tracking-la contracts`, which lists, by project, the events recorded for capital projects in the watched council districts. Each project shows its UPRS phase, cost, construction dates, contractor and address when the Bureau of Engineering reports it. There are two kinds of event:

- Changes in BOE's project reports (UPRS): a phase change ("Design → Bid & Award"), a new estimated cost, construction dates moving, a contractor named, a project newly listed, or a project no longer listed (finished or dropped).
- Board of Public Works items naming the project's Work Order: bids advertised, bids received, contract award, change orders, revised budgets, consultant task orders, termination and acceptance of the finished work.

Give one bullet per project that matters, not per event: what the project is and where, then what happened, newest first, with the amount when there is one. For example: "**Dec 18** · Echo Park — Sidewalk Repair Program Package No. 85: **contract awarded** to Axiom Group for $2,597,154.62, after the low bidder was found non-responsive. [Agenda](...) · [Project report](...)". Include phase changes, awards, bid results, terminations, completions and any cost or schedule change of more than a few months or about 10%, for projects in or near the watched neighborhoods, or in a park. Leave out routine change orders and funding tables, and projects elsewhere in the districts, unless they're large (about $10 million or more) or the change is unusual (a termination, a rebid, a cost doubling). When a Board item is listed here, don't list it again under the Board of Public Works. Link every bullet to its sources: the Board item's agenda and the project's UPRS report (its `uprs.url`). Leave the section out if nothing qualifies. Events not listed still count as covered once the digest is marked.

```markdown
# Tracking LA — <Month D, YYYY>

Agenda items from meetings <Month D> – <Month D, YYYY>, and decisions recorded from <journals and minutes of ...>. <N> items reviewed; <M> listed below.

## <Body's full name>

<One sentence on what this body decides or publishes.>

- **<Mon D>** · upcoming · <neighborhood> — <summary, rewritten if needed>. <Why it matters.> [Agenda](<url>) · [Staff report](<url>)
- **<Mon D>** · <neighborhood> — <item, in a few words>: **<approved 5–0 / continued to Oct 9 / withdrawn / ...>**. [Journal, minutes or Council File](<outcome source>)
```

Which decisions to include: every outcome for an item flagged in an earlier digest (marked `*` by `decisions`). For other items, only withdrawals, denials, continuances and split votes, plus anything you'd have listed as an agenda item. Leave out unanimous approvals of routine items. When an item has both a listed agenda entry and a decision, give one bullet with the outcome in it.

Rules:
- One section per body with anything listed, in this order: City Planning Commission, Area Planning Commissions (alphabetical), Cultural Heritage Commission, City Council, City Council committees (Planning and Land Use Management first), then any others. A committee's action is a recommendation to the full Council; when a decision says what Council did next (adopted, "Council action final"), say so.
- Full Council items (`data/items/council/`) that `follow` a committee item (same Council File) carry that item's summary. List one when `score` says "Council vote on ..., listed in a digest": an upcoming Council vote on something an earlier digest covered, e.g. "**Oct 14** · upcoming · Wilmington — Council votes on the Wilmington-Harbor City Community Plan Update, which PLUM approved Sep 22. [Agenda](...) · [Council File 25-0774](...)". Say what the committee recommended if the Council agenda's recommendations say. Other items that follow a committee item are listed only if you'd have listed the committee item. Items straight to Council (motions, resolutions, appointments, final maps, street lighting districts) are judged like any other agenda item. There's no separate decisions section.
- Within a section, every `upcoming` bullet comes before any past one: upcoming items soonest first, then past items and decisions newest first.
- Mark meetings on or after today's date as `upcoming`. Don't describe outcomes of past meetings unless an item or a recorded decision says what was decided.
- Don't refer to earlier or later digests ("first", "this time", "since last time", "as reported earlier"). Each digest should read the same way whenever it's generated. If a decision contradicts how an item was described before (e.g. it was withdrawn), state the outcome plainly.
- The Zoo Commission's Animal Updates report: name the animals actually arriving and leaving (with where from or to, and why if the report says, e.g. a breeding recommendation or a new exhibit) and notable births. Skip "ownership only" donations, which only transfer title to an animal already living elsewhere, and list deaths only for the larger, well-known animals.
- Routine items in Ian's neighborhoods (single houses, cell sites) get a short bullet with no "why it matters".
- Say where an item is in plain words ("in Echo Park"). Don't recite the selection rules in the digest ("Echo Park is a watched neighborhood", "A public park is involved"); the reader knows why items are there. Before calling a place inside, outside or next to the watched neighborhoods, in a bullet or a `flag` reason, check the list in `config/interests.yaml`.
- Every bullet links to its source: an agenda item to its agenda (and staff report, if any), a decision to the outcome source `decisions` prints under it (a Council File's decisions link the Council File, e.g. [Council File 25-0843](...)). `check` reports bullets without a link.
- Every section starts with its one sentence on what the body does.
- Keep the whole digest skimmable in two minutes.

If there's nothing to list (no items worth listing, no decisions, no contract events, no report backs), still write the digest, so a quiet day doesn't look like a broken one: the title, then an intro saying there were no new agenda items or decisions since the last digest (name its date) and why if it's clear (a holiday week, recesses, cancellations), then the sources failing from `data/health.json`, if any, as above. Nothing else.

Then mark everything you reviewed (items, decisions, contract events and report backs) as covered and check the files:

```
uv run tracking-la mark-digested YYYY-MM-DD
uv run tracking-la check
```

## 5. Commit

Commit `data/` and `geo/geocode-cache.json` with the message `Digest YYYY-MM-DD`, adding a line for each correction made during review, then push.

The push triggers `.github/workflows/publish.yml`, which opens a GitHub issue for the new digest (or updates it, if the digest was edited) and redeploys the site.
