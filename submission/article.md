# I Gave Every Company Its Own Hindsight Memory Bank

The second time my research agent looked at Stripe, it already knew what a blog had claimed about Stripe Billing's pricing the first time. It also knew that this was a blog's claim, not a fact. Getting both halves of that sentence right is what this article is about.

I built BusinessEdge AI, a competitive-intelligence workspace. You give it a company, it researches that company and its competitors on the open web, and it keeps what it learns. The "keeps" part is the hard part, and it's where [Hindsight agent memory](https://github.com/vectorize-io/hindsight) does the heavy lifting.

![BusinessEdge AI dashboard](images/dashboard.png)

## What the system does

The stack is deliberately boring:

- **FastAPI** backend, **Supabase** for auth and Postgres with row-level security.
- **Tavily** for web search, **Firecrawl** for extracting company websites.
- **Hindsight Cloud** for long-term memory, through the official Python SDK (`hindsight-client`).
- A **React + Vite** frontend that talks to the API with the user's Supabase token.

A research run looks like this:

1. **Recall** what memory already holds about the company and its competitors.
2. **Search and extract** fresh sources in parallel.
3. **Persist** every finding as an evidence row in Postgres: claim, source URL, category, confidence, verification status.
4. **Retain** the run's evidence and a summary of the run into the company's Hindsight bank.

Postgres is the system of record. Hindsight is the part that makes the next run, and the next question, smarter than the last one.

```
 Browser (React) ──JWT──▶ FastAPI ──RLS──▶ Supabase Postgres (evidence, runs, companies)
                              │
                              ├──▶ Tavily / Firecrawl (fresh sources)
                              │
                              └──▶ Hindsight Cloud: one bank per company
                                    recall before research, retain after
```

## The core decision: one bank per company

The first design question was where memory boundaries go. One shared bank with filters is tempting, because it's less to provision. But it's the wrong place for the boundary. In a multi-tenant product, the worst bug isn't a bad answer. It's a correct answer about someone else's company.

So every company gets its own Hindsight bank, and the bank ID is derived from the company's UUID, never from anything in the request:

```python
def bank_id_for(prefix: str, company_id: uuid.UUID) -> str:
    return f"{prefix}-company-{company_id}"
```

Code can only reach a bank after it has authorized the user against the company in Postgres. The bank is provisioned on first use with a mission that keeps Hindsight's reasoning scoped too: *"You are the competitive-intelligence memory of one company. Answer only from this company's stored memories."*

I didn't stop at the bank boundary. Every memory is also tagged with its company, and results are checked again on the way out:

```python
async def recall(self, query, *, kinds=None, max_tokens=4096, budget="mid", types=None):
    tags = [kind_tag(k) for k in kinds] if kinds else None
    hits = await self._audited(
        MemoryOperation.RECALL,
        lambda: self._provider.recall(
            self.bank_id, query, tags=tags, max_tokens=max_tokens, budget=budget, types=types
        ),
        ...
    )
    return self._only_own(hits)
```

`reflect` goes further: if an answer cites a memory that doesn't belong to the company in scope, the whole answer is withheld with an error. That is belt and braces, but memory leaks are the kind of bug you don't get to apologize for twice.

## Memory you can't trust is worse than no memory

Here's the thing nobody warns you about with agent memory: the moment your agent remembers web research, it starts laundering claims into facts. A blog says "Stripe Billing starts at $620 a month." Three weeks later the agent recalls it with the same confidence as something your own team typed in.

My fix was to make provenance a first-class part of every memory. Each retained item carries a `kind` tag, and the API maps that to a provenance label the UI shows next to every recalled memory:

- `user_provided`: the company profile, team notes, decisions, outcomes
- `unverified_research`: an excerpt from a public web source
- `system_record`: what the system itself did (for example, "research run X saved 11 evidence items")
- `ai_interpretation`: an earlier AI analysis or recommendation

The evidence itself is written so the label survives even if you only read the text:

```python
MemoryItem(
    content=_clip(
        f"Unverified web research excerpt about {e.subject_name} "
        f"({e.category}), from {source}"
        + (f" <{e.source_url}>" if e.source_url else "")
        + f": {e.claim}"
    ),
    context="Excerpt from a public web source. A claim by that source, "
    "not a verified fact.",
    timestamp=published or e.collected_at,
    document_id=f"{doc}-evidence-{e.id}",
    **base,
)
```

Then Hindsight surprised me. When I ran my end-to-end test against the real API, recall came back with memories I hadn't written. Hindsight consolidates related facts into **observations**: its own synthesized summaries across what you retained. My test's provenance assertion failed because those didn't map to any of my kinds.

The right answer wasn't to filter them out. They are often the most useful thing in the result. Instead, they get their own label:

```python
def provenance_for(kind: str | None, fact_type: str | None) -> str:
    if fact_type == "observation":
        return "memory_synthesis"  # consolidated by the memory service, not a source
    return PROVENANCE.get(kind or "", "unknown")
```

Now the UI says exactly what each memory is: what a user told us, what a website claimed, or what [Hindsight](https://hindsight.vectorize.io/) concluded from both.

![Hindsight recall with provenance labels](images/memory-recall.png)

## The bug that taught me how async retain works

Retaining a research run is a batch: one item per evidence row plus a run summary. I submit it asynchronously so the API can return fast, and a background step waits (up to 60 seconds) to confirm the operation went from `pending` to `completed`.

My first live run failed with an HTTP 400. My fake server in the test suite had been happily accepting batches where every item shared the run's `document_id`. Hindsight processes async batch items in parallel and rejects a batch with duplicate document IDs, which, once you think about it, is the only sane behavior.

The fix was one line per item (`document_id=f"{doc}-evidence-{e.id}"`), with the run ID kept in metadata so items of one run still group together. The more important fix was making the fake server enforce the same rule, so the test suite can never drift from the real API again. That's my standing rule now: **a fake is only useful if it is as strict as the real thing.**

## What it looks like in practice

A real run on `stripe.com`, focused on Products & Services and Pricing, finished with 11 evidence items, each with a source link, category, claim type and confidence.

![Evidence with sources](images/evidence.png)

Asking the company's memory "Stripe pricing" afterwards returned results like:

> **Unverified research:** EnrichLabs blog claims Stripe Billing paid tiers start at $620 a month on a 1-year contract for up to $100,000 monthly volume…

> **Unverified research:** Stripe offers three pricing models: pay as you go, subscription plans, or custom packages… (via official website)

The before/after is the point:

- **Before memory:** every run starts cold. Re-research Stripe next month and the agent has no idea what it found last time, or that it already saw a conflicting pricing claim.
- **After Hindsight:** the run starts by recalling earlier findings and team notes about the company and its competitors. The run's stats record whether prior memory was used, and that context is reported alongside the fresh evidence. It is never copied into it: only fresh sources become new evidence.

That last rule matters. Memory gives context, but evidence has to come from a source you can click.

I also tested isolation against the real API, not just mocks. Two users, two companies, two sessions. User B gets a 404 on every route for company A's memory, research and evidence. B's own recall contains nothing from A. And a direct query against B's Hindsight bank confirms the separation at the storage level too.

## Lessons learned

1. **Put the memory boundary where the tenant boundary is.** One bank per tenant, with the ID derived from an authorized identity, is simpler to reason about than one big bank with filters.
2. **Label provenance at write time.** You can't reconstruct where a memory came from after recall. Decide it when you retain.
3. **Expect the memory service to have opinions.** Hindsight's consolidated observations are a feature, not noise. Give them a label instead of filtering them.
4. **Make your fakes as strict as production.** My duplicate-`document_id` bug lived happily in tests until the real API rejected it.
5. **Check auth separately from connectivity.** My readiness endpoint reports `memory` and `memory_auth` separately. An API key that can only reach the inference API looks "up" but can't read a bank, and I'd rather see that on a health check than in a failed research run.

If you're building agents that work for more than one customer, spend your first day on memory boundaries and provenance, not prompts. The prompts get better on their own. Data that crossed a tenant boundary, or a claim stored as a fact, doesn't fix itself. If you want to go deeper on the concepts, Vectorize has a good primer on [what agent memory is](https://vectorize.io/what-is-agent-memory), and the [Hindsight docs](https://hindsight.vectorize.io/) cover banks, retain and recall in detail.
