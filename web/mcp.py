"""Stateless Streamable HTTP MCP, backed by the same read-only API views."""
import json
import re
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse, QueryDict
from django.views.decorators.csrf import csrf_exempt

from . import api

VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26')


def string(description, **kwargs):
    return {'type': 'string', 'description': description, 'maxLength': 300, **kwargs}


def multiple(description):
    return {'type': 'array', 'items': string(description), 'maxItems': 50, 'description': description}


PAGING = {key: {'type': 'integer', 'minimum': 1, 'maximum': maximum, 'description': description}
          for key, maximum, description in [('page', 1000000, 'Page number, starting at 1.'),
                                            ('per_page', 100, 'Results per page; default 30, maximum 100.')]}
SLUG = string('Record slug returned by search.', pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
GRANT_FILTERS = {
    'q': string('Search grant and institution names, including institution acronyms.'),
    'status': {'type': 'array', 'items': {'type': 'string', 'enum': ['active', 'open', 'upcoming', 'closed', 'all']},
               'maxItems': 5, 'description': 'Default active (open or upcoming). Use all for every round.'},
    **{key: multiple(description) for key, description in {
        'type': 'Grant types from get_filters.', 'stage': 'Career stages from get_filters.',
        'field': 'Field slugs; parent fields include children.', 'institution': 'Institution slugs.',
        'institution_type': 'Institution types from get_filters.', 'applicant': 'Applicant types from get_filters.',
        'country': 'Institution location: india and/or intl (International).',
        'for': 'Exclusive eligibility groups from get_filters.',
        'india': 'applicant and/or work; both must match when both are selected.'}.items()},
    'min': string('Minimum upper award amount in the selected currency; matches equivalent awards in any currency with a known rate.'),
    'max': string('Maximum upper award amount in the selected currency; matches equivalent awards in any currency with a known rate.'),
    'currency': string('ISO currency code of min/max, default INR. For example USD or EUR; must have a known exchange rate.'),
    'sort': string('Result order. Default relevance with q, otherwise deadline (soonest first; latest first when status is only closed). '
                   'amount is highest INR-equivalent upper amount first; recent is newest first; relevance requires q.',
                   enum=['deadline', 'amount', 'recent', 'name', 'relevance']),
    **PAGING,
}


def tool(name, description, view, path, properties, required=()):
    return name, (view, path, {'name': name, 'description': description,
        'inputSchema': {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False},
        'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}})


TOOLS = dict([
    tool('search_grants', 'Find published funding opportunities. Returns paginated summaries; use get_grant for eligibility and application instructions.',
         api.grants, '/api/grants/', GRANT_FILTERS),
    tool('get_grant', 'Full public grant record, eligibility, funding, deadlines, official links and linked rounds.',
         api.grant, '/api/grants/{slug}/', {'slug': SLUG}, ['slug']),
    tool('search_institutions', 'Find published funding institutions by name, country or type.',
         api.institutions, '/api/institutions/', {'q': string('Institution name or acronym.'),
         'country': string('Two-letter country code, for example IN.'), 'type': multiple('Institution types from get_filters.'), **PAGING}),
    tool('get_institution', 'Institution details, parent, children and link to its grants.',
         api.institution, '/api/institutions/{slug}/', {'slug': SLUG}, ['slug']),
    tool('get_filters', 'Discover supported filter values and the field hierarchy before searching.',
         api.filters, '/api/filters/', {}),
])


def valid(value, schema):
    kind = schema['type']
    if kind == 'string':
        return (isinstance(value, str) and len(value) <= schema.get('maxLength', 300)
                and ('enum' not in schema or value in schema['enum'])
                and ('pattern' not in schema or re.fullmatch(schema['pattern'], value) is not None))
    if kind == 'integer':
        return type(value) is int and schema['minimum'] <= value <= schema['maximum']
    if kind == 'array':
        return isinstance(value, list) and len(value) <= schema['maxItems'] and all(valid(v, schema['items']) for v in value)
    return False


def call(request, name, args):
    view, path, definition = TOOLS[name]
    schema = definition['inputSchema']
    if (any(key not in args for key in schema['required']) or any(
            key not in schema['properties'] or not valid(value, schema['properties'][key]) for key, value in args.items())):
        return {'content': [{'type': 'text', 'text': 'Invalid tool arguments; follow the tool input schema.'}], 'isError': True}
    path_args = {key: args[key] for key in schema['required']}
    query = urlencode({key: value for key, value in args.items() if key not in path_args}, doseq=True)
    sub = HttpRequest()
    sub.method = 'GET'
    sub.path = sub.path_info = path.format(**path_args)
    sub.META = {**request.META, 'REQUEST_METHOD': 'GET', 'QUERY_STRING': query}
    sub.GET = QueryDict(query)
    response = view(sub, **path_args)
    data = json.loads(response.content)
    return {'content': [{'type': 'text', 'text': response.content.decode()}],
            'structuredContent': data, 'isError': response.status_code != 200}


def error(id, code, message, status=200):
    return JsonResponse({'jsonrpc': '2.0', 'id': id, 'error': {'code': code, 'message': message}}, status=status)


@csrf_exempt  # No credentials or mutations; public reads only.
def mcp(request):
    origin = request.headers.get('Origin')
    allowed = {request.build_absolute_uri('/').rstrip('/'), *settings.CSRF_TRUSTED_ORIGINS}
    if origin and origin not in allowed:
        return HttpResponse(status=403)
    if request.method != 'POST':
        return HttpResponse(status=405, headers={'Allow': 'POST'})
    if request.headers.get('MCP-Protocol-Version', VERSIONS[-1]) not in VERSIONS:
        return error(None, -32600, 'Unsupported protocol version', 400)
    if request.content_type != 'application/json':
        return HttpResponse(status=415)
    if len(request.body) > 65536:
        return HttpResponse(status=413)
    try:
        msg = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return error(None, -32700, 'Parse error')
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0':
        return error(None, -32600, 'Invalid request')
    id = msg.get('id')
    if id is not None and type(id) not in (str, int):
        return error(None, -32600, 'Invalid request id')
    if 'method' not in msg and ('result' in msg or 'error' in msg):
        return HttpResponse(status=202)
    method, params = msg.get('method'), msg.get('params', {})
    if not isinstance(method, str):
        return error(id, -32600, 'Invalid method')
    if not isinstance(params, dict):
        return error(id, -32602, 'Invalid params')
    if 'id' not in msg:
        return HttpResponse(status=202)
    if method == 'initialize':
        version = params.get('protocolVersion')
        result = {'protocolVersion': version if version in VERSIONS else VERSIONS[0],
                  'capabilities': {'tools': {}}, 'serverInfo': {'name': 'india-science-grants', 'version': '1.0'},
                  'instructions': 'Search public research funding. Check full eligibility and official sources before advising applicants. Missing deadlines do not confirm that applications are open.'}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': [definition for _, _, definition in TOOLS.values()]}
    elif method == 'tools/call':
        name, args = params.get('name'), params.get('arguments', {})
        if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
            return error(id, -32602, 'Unknown tool or invalid arguments')
        result = call(request, name, args)
    else:
        return error(id, -32601, 'Method not found')
    response = JsonResponse({'jsonrpc': '2.0', 'id': id, 'result': result}, json_dumps_params={'ensure_ascii': False})
    response['Cache-Control'] = 'no-store'
    return response
