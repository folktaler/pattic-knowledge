"""MCP tools for the knowledge records. web.mcp does the protocol; this swaps in PATTIC's own tools and description."""
import json
from urllib.parse import urlencode

from django.http import HttpRequest, JsonResponse, QueryDict
from django.views.decorators.csrf import csrf_exempt

from web import mcp as grants_mcp
from web.mcp import PAGING, SLUG, multiple, string, tool, valid

from . import api, public
from .choices import Kind, Source


def one_of(values, description):
    return {'type': 'array', 'items': {'type': 'string', 'enum': [str(v) for v in values]}, 'maxItems': len(values),
            'description': description}


FILTERS = {
    'q': string('Words to find in titles, sections of law cited, law areas and summaries.'),
    'law': multiple('Law area slugs from list_law_areas.'),
    'status': one_of([*public.STATUSES, 'all'], 'Default current and awaiting_answer. superseded means a newer law has replaced it.'),
    'source': one_of(Source.values, 'Where the record comes from.'),
    'contributor': multiple('Contributor slugs from search_contributors.'),
}
DAY = {'pattern': r'^\d{4}-\d{2}-\d{2}$'}

TOOLS = dict([
    tool('search_knowledge', 'Find answers, announcements, deadlines, courses and concepts on compliance for Indian '
         'non-profits. Returns paginated summaries, each with a link to its original source. over is true for a course or '
         'webinar that has taken place, and null when that is not known.',
         api.knowledge, '/api/knowledge/', {**FILTERS, 'kind': one_of(Kind.values, 'Kinds of record. qa is a question with its answer.'),
         'sort': string('Default relevance with q, otherwise newest. due puts the next due date first.', enum=list(api.SORTS)), **PAGING}),
    tool('get_record', 'One full record: summary, the question and short answer of a qa, law area, sections cited, credits, due dates, status, whether a course is over, and source link.',
         api.record, '/api/knowledge/{slug}/', {'slug': SLUG}, ['slug']),
    tool('list_deadlines', 'Compliance due dates in date order, one result per date.', api.deadlines, '/api/deadlines/',
         {**FILTERS, 'from': string('First day, as YYYY-MM-DD. Default today.', **DAY),
          'to': string('Last day, as YYYY-MM-DD.', **DAY), **PAGING}),
    tool('search_contributors', 'Find the people and organisations that records are credited to.',
         api.contributors, '/api/contributors/', {'q': string('Name.'), **PAGING}),
    tool('get_contributor', 'One contributor, with their parent organisation or members.',
         api.contributor, '/api/contributors/{slug}/', {'slug': SLUG}, ['slug']),
    tool('list_law_areas', 'Law areas, with the number of records on each.', api.law_areas, '/api/law-areas/',
         {'q': string('Name.'), **PAGING}),
])
INSTRUCTIONS = ('Compliance knowledge for Indian non-profits from the PATTIC forum, library and newsletters. Records are short '
                'summaries: give the source link, and the date and status of each record. For educational purposes only; '
                'tell people to consult a qualified professional for their own case.')


def call(request, name, args):
    """As web.mcp.call, which can only see its own tools."""
    view, path, definition = TOOLS[name]
    schema = definition['inputSchema']
    if any(key not in args for key in schema['required']) or any(
            key not in schema['properties'] or not valid(value, schema['properties'][key]) for key, value in args.items()):
        return {'content': [{'type': 'text', 'text': 'Invalid tool arguments; follow the tool input schema.'}], 'isError': True}
    path_args = {key: args[key] for key in schema['required']}
    query = urlencode({key: value for key, value in args.items() if key not in path_args}, doseq=True)
    sub = HttpRequest()
    sub.method = 'GET'
    sub.path = sub.path_info = path.format(**path_args)
    sub.META = {**request.META, 'REQUEST_METHOD': 'GET', 'QUERY_STRING': query}
    sub.GET = QueryDict(query)
    response = view(sub, **path_args)
    return {'content': [{'type': 'text', 'text': response.content.decode()}],
            'structuredContent': json.loads(response.content), 'isError': response.status_code != 200}


@csrf_exempt  # No credentials or mutations; public reads only.
def mcp(request):
    if request.method == 'POST' and request.content_type == 'application/json' and len(request.body) <= 65536:
        try:
            message = json.loads(request.body)
        except ValueError:
            message = None
    else:
        message = None
    method = message.get('method') if isinstance(message, dict) else None
    name = None
    if method == 'tools/call':
        params = message.get('params')
        name, args = (params.get('name'), params.get('arguments', {})) if isinstance(params, dict) else (None, None)
        # web.mcp must check the request but never run one of its own tools, so it is asked for the list instead.
        known = isinstance(name, str) and name in TOOLS and isinstance(args, dict)
        request._body = json.dumps({**message, 'method': 'tools/list' if known else 'tools/call',
                                    'params': {} if known else {'name': None}}).encode()
    response = grants_mcp.mcp(request)
    if response.status_code != 200 or method not in ('initialize', 'tools/list', 'tools/call'):
        return response
    data = json.loads(response.content)
    if 'result' not in data:
        return response
    if method == 'initialize':
        data['result'].update(serverInfo={'name': 'pattic-knowledge', 'version': '1.0'}, instructions=INSTRUCTIONS)
    elif method == 'tools/list':
        data['result'] = {'tools': [definition for _, _, definition in TOOLS.values()]}
    else:
        data['result'] = call(request, name, args)
    response = JsonResponse(data, json_dumps_params={'ensure_ascii': False})
    response['Cache-Control'] = 'no-store'
    return response
