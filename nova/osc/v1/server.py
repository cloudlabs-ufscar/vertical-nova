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

"""``openstack server vcpus set|show|list``."""

import time
import urllib.parse

from osc_lib.command import command
from osc_lib import exceptions

from nova.osc.v1 import common

SHOW_COLUMNS = ('id', 'name', 'status', 'task_state', 'vcpus_current',
                'vcpus_min', 'vcpus_max', 'vertical', 'autocare')

# instance metadata key of Autocare (nova.conf [autocare] metadata_key)
AUTOCARE_KEY = 'autocare'


def _autocare(server):
    value = str((server.get('metadata') or {}).get(AUTOCARE_KEY, ''))
    return value.strip().lower() in ('1', 'true', 'yes', 'on', 'y', 't')


def _row(server):
    vmax = server.get('vcpus_max')
    return {
        'id': server['id'],
        'name': server.get('name'),
        'status': server.get('status'),
        'task_state': server.get('OS-EXT-STS:task_state'),
        'vcpus_current': server.get('vcpus_current'),
        'vcpus_min': server.get('vcpus_min'),
        'vcpus_max': vmax,
        'vertical': vmax is not None,
        'autocare': _autocare(server),
    }


class ShowServerVcpus(command.ShowOne):
    """Show the vCPUs of a server: now, minimum and maximum."""

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument('server', metavar='<server>',
                            help='Server (name or ID)')
        return parser

    def take_action(self, parsed_args):
        compute = self.app.client_manager.vertical_scaling
        server_id = common.find_server(compute, parsed_args.server)
        row = _row(common.get_server(compute, server_id))
        return SHOW_COLUMNS, tuple(row[c] for c in SHOW_COLUMNS)


class SetServerVcpus(command.Command):
    """Change the vCPUs of a server of a vertical flavor, live.

    The new number must be between the flavor vcpus (the minimum, used at
    boot) and its hw:vcpus_max. The change is asynchronous unless --wait is
    given; growing fails (HTTP 409) when the project cores quota or the
    VCPU capacity of the compute host is exhausted.
    """

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument('server', metavar='<server>',
                            help='Server (name or ID)')
        parser.add_argument('vcpus', metavar='<vcpus>', type=int,
                            help='Absolute number of vCPUs the server must '
                                 'have')
        parser.add_argument('--wait', action='store_true',
                            help='Wait until the change is done; fail if it '
                                 'failed')
        parser.add_argument('--timeout', metavar='<seconds>', type=int,
                            default=120,
                            help='Seconds to wait with --wait (default 120)')
        return parser

    def take_action(self, parsed_args):
        compute = self.app.client_manager.vertical_scaling
        server_id = common.find_server(compute, parsed_args.server)
        common.get_server(compute, server_id)  # checks the microversion
        resp = common.request(
            compute, 'post', '/servers/%s/action' % server_id,
            json={'setVcpus': {'vcpus': parsed_args.vcpus}})
        if not parsed_args.wait:
            return
        request_id = resp.headers.get('x-openstack-request-id')
        deadline = time.time() + parsed_args.timeout
        while True:
            server = common.get_server(compute, server_id)
            if not server.get('OS-EXT-STS:task_state'):
                break
            if time.time() > deadline:
                raise exceptions.CommandError(
                    'Timed out waiting for the vCPU change of server %s.'
                    % server_id)
            time.sleep(1)
        if server['vcpus_current'] != parsed_args.vcpus:
            raise exceptions.CommandError(
                'Changing the vCPUs of server %(server)s to %(vcpus)d '
                'failed; see "openstack server event show %(server)s '
                '%(req)s".' % {'server': server_id,
                               'vcpus': parsed_args.vcpus,
                               'req': request_id})


class ListServerVcpus(command.Lister):
    """List servers with their vCPUs: now, minimum and maximum."""

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument('--all-projects', action='store_true',
                            help='Include servers of all projects (admin)')
        parser.add_argument('--vertical', action='store_true',
                            help='Only servers of vertical flavors')
        parser.add_argument('--long', action='store_true',
                            help='Also show the status and task state')
        return parser

    def take_action(self, parsed_args):
        compute = self.app.client_manager.vertical_scaling
        query = {'limit': 1000}
        if parsed_args.all_projects:
            query['all_tenants'] = 1
        servers = []
        while True:
            page = common.request(
                compute, 'get',
                '/servers/detail?' + urllib.parse.urlencode(query)).json()
            servers.extend(page['servers'])
            if not page.get('servers_links') or not page['servers']:
                break
            query['marker'] = page['servers'][-1]['id']

        rows = [_row(s) for s in servers]
        if servers and 'vcpus_current' not in servers[0]:
            raise exceptions.CommandError(
                'The compute API does not support vertical scaling '
                '(microversion %s).' % common.MICROVERSION)
        if parsed_args.vertical:
            rows = [r for r in rows if r['vertical']]

        columns = ['id', 'name']
        headers = ['ID', 'Name']
        if parsed_args.long:
            columns += ['status', 'task_state']
            headers += ['Status', 'Task State']
        columns += ['vcpus_current', 'vcpus_min', 'vcpus_max', 'autocare']
        headers += ['vCPUs', 'Min', 'Max', 'Autocare']
        return headers, (tuple(r[c] for c in columns) for r in rows)
