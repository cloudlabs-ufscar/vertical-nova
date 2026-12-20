#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""Helpers shared by the vertical scaling CLI commands."""

from osc_lib import exceptions
from oslo_serialization import jsonutils

MICROVERSION = '2.105'
VCPUS_MAX_SPEC = 'hw:vcpus_max'
VCPUS_PLACEMENT_SPEC = 'hw:vcpus_placement'
PLACEMENT_CHOICES = ('current', 'max')


def _error_message(resp):
    detail = resp.text
    try:
        body = jsonutils.loads(detail)
        detail = next(iter(body.values()))['message']
    except Exception:
        pass
    return 'HTTP %s: %s' % (resp.status_code, detail)


def request(compute, method, url, **kwargs):
    """Call the compute API with microversion 2.105.

    Raw requests through the SDK proxy do not raise on HTTP errors, so the
    status is checked here and the nova error message is shown to the user.
    """
    resp = getattr(compute, method)(url, microversion=MICROVERSION, **kwargs)
    if resp.status_code >= 400:
        raise exceptions.CommandError(_error_message(resp))
    return resp


def find_server(compute, name_or_id):
    """Find a server by name or ID, in the project or (admin) any project."""
    server = compute.find_server(name_or_id, ignore_missing=True)
    if server is None:
        try:
            server = compute.find_server(name_or_id, ignore_missing=True,
                                         all_projects=True)
        except Exception:
            server = None
    if server is None:
        raise exceptions.CommandError('No server with a name or ID of '
                                      '"%s" exists.' % name_or_id)
    return server.id


def get_server(compute, server_id):
    server = request(compute, 'get', '/servers/%s' % server_id).json()
    server = server['server']
    if 'vcpus_current' not in server:
        raise exceptions.CommandError(
            'The compute API does not support vertical scaling '
            '(microversion %s).' % MICROVERSION)
    return server


def find_flavor(compute, name_or_id):
    """Find a flavor (public or private) by name or ID; return its dict."""
    flavor = compute.find_flavor(name_or_id, ignore_missing=True,
                                 get_extra_specs=False)
    if flavor is None:
        # private flavors are only listed with is_public=None
        for f in list_flavors(compute):
            if name_or_id in (f['id'], f['name']):
                return f
        raise exceptions.CommandError('No flavor with a name or ID of '
                                      '"%s" exists.' % name_or_id)
    return request(compute, 'get', '/flavors/%s' % flavor.id).json()['flavor']


def list_flavors(compute):
    """All flavors, public and private, with their extra specs."""
    return request(compute, 'get',
                   '/flavors/detail?is_public=None').json()['flavors']


def vcpus_max(flavor):
    """hw:vcpus_max of a flavor dict if it makes it vertical, else None."""
    try:
        value = int((flavor.get('extra_specs') or {}).get(VCPUS_MAX_SPEC))
    except (TypeError, ValueError):
        return None
    return value if value > int(flavor['vcpus']) else None
