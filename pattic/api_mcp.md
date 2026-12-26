Read-only access to the published records on this site: answers, announcements, deadlines, courses and concepts on compliance for Indian non-profits. No key or account is needed.

Records are short summaries. Each one has a link to its original on the PATTIC forum, in the library or in a newsletter. Give people that link, with the date and status of the record. This content is for educational purposes. Laws change. Check the source and consult a qualified professional for your own case.

## API

Every address returns JSON. Add `page` and `per_page` (up to 100) to any list.

| Address | What it returns |
| --- | --- |
| `/api/knowledge/` | Records, newest first |
| `/api/knowledge/{slug}/` | One record in full |
| `/api/deadlines/` | Due dates in date order, from today |
| `/api/contributors/` | People and organisations that records are credited to |
| `/api/contributors/{slug}/` | One contributor, with their parent organisation or members |
| `/api/law-areas/` | Law areas, with the number of records on each |
| `/api/law-areas/{slug}/` | One law area |

### Filters for records and deadlines

Repeat a filter to match any of its values, eg: `?law=fcra&law=gst`.

- `q`: words to find
- `kind`: `qa`, `announcement`, `deadline`, `course` or `concept` (records only)
- `law`: slugs from `/api/law-areas/`
- `status`: `current`, `awaiting_answer`, `superseded` or `all`. The default is current and awaiting an answer.
- `source`: `forum`, `library` or `newsletter`
- `contributor`: slugs from `/api/contributors/`
- `sort`: `newest`, `due` or `relevance` (records only)
- `from` and `to`: dates such as `2027-01-31` (deadlines only)

## MCP

Address: `/mcp/knowledge/` (streamable HTTP, no sign-in)

Tools: `search_knowledge`, `get_record`, `list_deadlines`, `search_contributors`, `get_contributor` and `list_law_areas`.
