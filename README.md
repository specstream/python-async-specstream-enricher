# Async CSV enrichment from the live web with SpecStream

Give it a CSV of company names or domains; it returns each company's website, homepage title, a description read from the page, the emails and LinkedIn, X and GitHub profiles the homepage prints, and the pages each value came from. It runs on [SpecStream](https://specstream.ai/search-api?src=gh-async-enricher), the live web data engine: a fast web search finds the site when a row has only a name, and the Extract API reads up to 20 homepages per call. Python 3.9+, standard library only, `asyncio` with as many calls in flight as you set.

| Step | API | Price |
|---|---|---|
| Find the website of a row with only a name | `GET /v1/web-search?speed=fast` | $1 per 1,000 searches, 937 ms median |
| Read the homepage, its emails and its links | `POST /v1/extract` with `include: ["links"]` | $0.80 per 1,000 pages |

So 10,000 rows with names only cost at most $18, and 10,000 rows that already carry a domain at most $8. New accounts get $2 of free credit, which is 2,000 fast searches, with no card.

## Run

```bash
git clone https://github.com/specstream/python-async-specstream-enricher
cd python-async-specstream-enricher

python enrich.py examples/companies.csv enriched.csv --dry-run      # prices the run, no key, no call
export SPECSTREAM_API_KEY=your_key                                   # Agents & API at specstream.ai/workspace
python enrich.py examples/companies.csv enriched.csv --max-usd 1
```

```
5 rows, 0 already in enriched.csv, 5 to enrich: at most $0.0070 (fast search $1 per 1,000, page read $0.80 per 1,000)
5 of 5 rows, $0.0070 spent
```

The input needs a `company` (or `name`, `organization`, `account`) column, a `domain` (or `website`, `url`) column, or both; name others with `--name-col` and `--domain-col`. Every input column is kept as it is, and these are added (when the input already has a column of the same name, the found value goes to `specstream_<name>`):

| Column | What it holds |
|---|---|
| `website` | the domain given, or the first search result that is the company's own site and not a directory or profile |
| `title`, `description` | the homepage's title and its first real paragraph, read live |
| `emails` | the addresses the homepage prints |
| `linkedin`, `x`, `github` | the company profiles the homepage links to |
| `read_status` | `ok`, or why the page gave no text: `blocked`, `not_found`, `empty`, `failed` |
| `sources` | the homepage read and the search results the website came from |
| `enriched_at` | when the row was read, UTC |

## What it does for throughput and safety

* Searches and page reads run at once, up to `--concurrency` (16 by default), and homepages go 20 to an Extract call.
* `--max-usd` is a hard cap: the run prices each chunk of `--chunk` rows (200 by default) before it starts it and stops before one that would pass the cap.
* Each finished chunk is written at once, and a second run skips every row already in the output, so a stopped run resumes where it ended.
* A `429` or `503` is sent again after its `Retry-After`; an empty balance (`402`) or a refused key stops the run with the rows saved.
* With no `SPECSTREAM_API_KEY` it stops before the first call.

## Test

```bash
python -m unittest discover -s tests -v     # offline, against a local fake of the API with null and empty fields
python tests/live_check.py                  # live and free: both routes answer and ask for a key
```

## Links

* Search API: [specstream.ai/search-api](https://specstream.ai/search-api)
* Extract API: [specstream.ai/extract-api](https://specstream.ai/extract-api)
* Benchmarks (first on WideSearch and 99 on SimpleQA Verified): [specstream.ai/benchmarks](https://specstream.ai/benchmarks)
* Ready company and business lists: [specstream.ai/data](https://specstream.ai/data)
* Prices: [specstream.ai/pricing](https://specstream.ai/pricing), and the [Monthly Pro Pass](https://specstream.ai/v1/billing/credit-plans/checkout?plan=starter) at $49 a month: 5,000 ready list rows a month and $49 of API credit

## Related data and plans

* Side by side: [SerpApi alternative](https://specstream.ai/alternatives/serpapi), [Exa alternative](https://specstream.ai/alternatives/exa), [Tavily alternative](https://specstream.ai/alternatives/tavily), [Firecrawl alternative](https://specstream.ai/alternatives/firecrawl)
* Open samples with DOIs: [SpecStream tools](https://zenodo.org/records/23904369) and [Open Web Authority 100K](https://zenodo.org/records/24798026)
* API reference, quickstarts and the MCP server: [specstream.ai/docs](https://specstream.ai/docs)
* Every request ready to run in Postman: [SpecStream API collection](https://www.postman.com/specstream-9463290/specstream/collection/b1o0cmn/specstream-api)
* Ready datasets searched in plain words: [dataset finder](https://specstream.ai/tools/dataset-finder)
* Current offers: [specstream.ai/deals](https://specstream.ai/deals)
* Monthly plans: Starter $49, Growth $199 and Scale $499, each fee paid back as API credit; Enterprise from $2,500 a month. Every new account starts with $2 of credit, no card: [specstream.ai/pricing](https://specstream.ai/pricing)

## License

MIT
