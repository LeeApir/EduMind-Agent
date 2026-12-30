"""Offline OpenAPI integrity and secret/consent example validation."""
import json
import sys
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[1]


def check_contract() -> dict[str, int]:
    doc = json.loads((ROOT / 'docs/api/openapi.yaml').read_text())
    operation_ids: set[str] = set()
    refs = 0
    implemented = 0
    # Import registration only: lazy lifespan/credentials never touch DB/Provider here.
    sys.path.insert(0, str(ROOT / 'backend'))
    from fastapi.routing import APIRoute

    from app.main import app

    def walk(value: object) -> None:
        nonlocal refs
        if isinstance(value, dict):
            for key, item in value.items():
                if key == '$ref':
                    assert isinstance(item, str) and item.startswith('#/'), item
                    resolved: object = doc
                    for part in item[2:].split('/'):
                        assert isinstance(resolved, dict)
                        resolved = resolved[part.replace('~1', '/').replace('~0', '~')]
                    refs += 1
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(doc)
    schema_doc = {'$schema': 'https://json-schema.org/draft/2020-12/schema', **doc}
    registry = Registry().with_resource('urn:edumind:contract', Resource.from_contents(schema_doc))
    examples = 0
    for path, methods in doc['paths'].items():
        for method, operation in methods.items():
            if method not in {'get', 'post', 'put', 'patch', 'delete'}:
                continue
            oid = operation['operationId']
            assert oid not in operation_ids, oid
            operation_ids.add(oid)
            if operation.get('deprecated') and '410' in operation['responses']:
                routes = [route for route in app.routes if isinstance(route, APIRoute)
                          and route.path == path and method.upper() in route.methods]
                assert len(routes) == 1 and routes[0].operation_id == oid, (path, method, oid)
                assert routes[0].status_code == 410
                assert 'requestBody' not in operation
                implemented += 1
                continue
            if path.startswith('/api/settings/'):
                runtime = app.openapi()['paths'][path][method]
                for field in ('operationId', 'requestBody', 'parameters'):
                    assert operation.get(field) == runtime.get(field), (path, method, field)
                if path.startswith('/api/settings/dispatch-permissions'):
                    for status in {'200', '201'} & operation['responses'].keys():
                        content = operation['responses'][status]['content']['application/json']
                        actual = runtime['responses'][status]['content']['application/json']
                        assert content['schema'] == actual['schema'], (path, method, status)
                        ref = content['schema']['$ref']
                        Draft202012Validator({'$ref': 'urn:edumind:contract' + ref},
                                             registry=registry).validate(content['example'])
                        examples += 1
                implemented += 1
            if 'x-implementation-task' not in operation:
                continue
            status = operation['x-runtime-status']
            assert status in {'planned', 'implemented'}
            if status == 'implemented':
                matches = [route for route in app.routes if isinstance(route, APIRoute)
                           and route.path == path and method.upper() in route.methods
                           and route.operation_id == oid]
                assert len(matches) == 1, (path, method, oid)
                implemented += 1
            assert operation['security'] == [{'sessionCookie': []}]
            if method != 'get':
                assert any(p.get('$ref', '').endswith('/CsrfToken') for p in operation['parameters'])
            if method in {'patch', 'delete'}:
                assert any(p.get('name') == 'If-Match' for p in operation['parameters'])
            for container in [operation.get('requestBody', {}), *operation['responses'].values()]:
                for content in container.get('content', {}).values():
                    if 'example' not in content:
                        continue
                    schema = content['schema']
                    if '$ref' in schema:
                        schema = {'$ref': 'urn:edumind:contract' + schema['$ref']}
                    Draft202012Validator(schema, registry=registry).validate(content['example'])
                    examples += 1
    schemas = doc['components']['schemas']
    for name, schema in schemas.items():
        if name.startswith(('Provider', 'TemporaryCredential', 'ModelPreference')):
            Draft202012Validator.check_schema(schema)
    # Preserve the retired payload tests without advertising a retired request body.
    create = {'provider_type': 'openai-compatible', 'display_name': 'Fixture',
              'base_url': 'https://gateway.example.invalid/v1', 'credential_mode': 'persistent',
              'secret': {'api_key': 'fixture-only'}}
    account_create = Draft202012Validator({'$ref': 'urn:edumind:contract#/components/schemas/ProviderCreate'}, registry=registry)
    current = {'provider_type': 'openai_compatible', 'display_name': 'Fixture',
               'base_url': 'https://gateway.example.invalid/v1', 'timeout_ms': 10000,
               'protocol': 'chat_completions', 'secret': {'api_key': 'fixture-only'}}
    account_create.validate(current)
    assert not account_create.is_valid({**current, 'owner_id': 'another-owner'})
    assert not account_create.is_valid({**current, 'timeout_ms': 0})
    validator = Draft202012Validator({'$ref': 'urn:edumind:contract#/components/schemas/ProviderConnectionCreate'}, registry=registry)
    invalid = deepcopy(create)
    invalid['user_id'] = 'someone-else'
    assert not validator.is_valid(invalid)
    invalid = deepcopy(create)
    del invalid['secret']
    assert not validator.is_valid(invalid)
    invalid = deepcopy(create)
    invalid['credential_mode'] = 'temporary'
    assert not validator.is_valid(invalid)
    del invalid['secret']
    assert validator.is_valid(invalid)
    invalid['is_local'] = True
    assert not validator.is_valid(invalid)
    consent = Draft202012Validator({'$ref': 'urn:edumind:contract#/components/schemas/ProviderDataConsent'}, registry=registry)
    assert not consent.is_valid({'accepted': False, 'config_version': 1, 'model_id': 'test', 'data_categories': ['probe']})
    view = schemas['ProviderConnection']['properties']
    assert not {'secret', 'api_key', 'encrypted_api_key', 'user_id', 'originating_session_hash'} & set(view)
    assert schemas['ProviderConnection']['additionalProperties'] is False
    assert schemas['ProviderSecret']['writeOnly'] is True
    for key in schemas['ProviderCapability']['properties']:
        if key not in {'source', 'version'}:
            assert schemas['ProviderCapability']['properties'][key]['type'] == ['boolean', 'null']
    assert 'get' not in doc['paths']['/api/providers/connections/{connection_id}/models/refresh']
    return {'references': refs, 'unique_operations': len(operation_ids),
            'validated_examples': examples, 'implemented_operations': implemented}


if __name__ == '__main__':
    print(json.dumps(check_contract()))
