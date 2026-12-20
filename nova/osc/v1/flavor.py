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

"""``openstack flavor vertical create|list|show|set``."""

import logging

from osc_lib.command import command
from osc_lib import exceptions

from nova.osc.v1 import common

LOG = logging.getLogger(__name__)

SHOW_COLUMNS = ('id', 'name', 'vcpus_min', 'vcpus_max', 'placement', 'ram',
                'disk', 'ephemeral', 'swap', 'is_public')


def _row(flavor):
    specs = flavor.get('extra_specs') or {}
    return {
        'id': flavor['id'],
        'name': flavor['name'],
        'vcpus_min': flavor['vcpus'],
        'vcpus_max': common.vcpus_max(flavor),
        'placement': specs.get(common.VCPUS_PLACEMENT_SPEC) or 'default',
        'ram': flavor['ram'],
        'disk': flavor['disk'],
        'ephemeral': flavor.get('OS-FLV-EXT-DATA:ephemeral', 0),
        'swap': flavor.get('swap') or 0,
        'is_public': flavor.get('os-flavor-access:is_public', True),
    }


def _show(flavor):
    row = _row(flavor)
    return SHOW_COLUMNS, tuple(row[c] for c in SHOW_COLUMNS)


def _add_placement_arg(parser):
    parser.add_argument(
        '--placement', metavar='<strategy>',
        choices=common.PLACEMENT_CHOICES,
        help='VCPU allocation in Placement (hw:vcpus_placement): "current" '
             'allocates the vCPUs the server has now, "max" the maximum. '
             'Default: nova.conf [compute] vcpus_placement_strategy')


class CreateVerticalFlavor(command.ShowOne):
    """Create a vertical flavor (vCPUs changeable live).

    Servers boot with --vcpus-min vCPUs and can change them live up to
    --vcpus-max (hw:vcpus_max) with "openstack server vcpus set".
    """

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument('name', metavar='<flavor-name>',
                            help='New flavor name')
        parser.add_argument('--id', metavar='<id>',
                            help='Flavor ID (default: generated)')
        parser.add_argument('--vcpus-min', metavar='<vcpus>', type=int,
                            required=True,
                            help='vCPUs at boot, the minimum (flavor vcpus)')
        parser.add_argument('--vcpus-max', metavar='<vcpus>', type=int,
                            required=True,
                            help='Maximum vCPUs live (hw:vcpus_max)')
        parser.add_argument('--ram', metavar='<size-mb>', type=int,
                            required=True, help='Memory size in MB')
        parser.add_argument('--disk', metavar='<size-gb>', type=int,
                            default=0, help='Root disk size in GB')
        parser.add_argument('--ephemeral', metavar='<size-gb>', type=int,
                            default=0, help='Ephemeral disk size in GB')
        parser.add_argument('--swap', metavar='<size-mb>', type=int,
                            default=0, help='Swap size in MB')
        _add_placement_arg(parser)
        public = parser.add_mutually_exclusive_group()
        public.add_argument('--public', dest='public', action='store_true',
                            default=True, help='Public flavor (default)')
        public.add_argument('--private', dest='public', action='store_false',
                            help='Private flavor')
        parser.add_argument('--project', metavar='<project>',
                            action='append', default=[],
                            help='Give a project access to the private '
                                 'flavor (name or ID; repeatable)')
        parser.add_argument('--project-domain', metavar='<domain>',
                            help='Domain the projects belong to')
        return parser

    def _project_ids(self, parsed_args):
        if not parsed_args.project:
            return []
        from openstackclient.identity import common as identity_common
        identity = self.app.client_manager.identity
        return [identity_common.find_project(
                    identity, p, parsed_args.project_domain).id
                for p in parsed_args.project]

    def take_action(self, parsed_args):
        if parsed_args.vcpus_max <= parsed_args.vcpus_min:
            raise exceptions.CommandError(
                '--vcpus-max must be greater than --vcpus-min.')
        if parsed_args.project and parsed_args.public:
            raise exceptions.CommandError(
                '--project is only valid with --private.')
        compute = self.app.client_manager.vertical_scaling
        project_ids = self._project_ids(parsed_args)

        body = {'name': parsed_args.name,
                'vcpus': parsed_args.vcpus_min,
                'ram': parsed_args.ram,
                'disk': parsed_args.disk,
                'OS-FLV-EXT-DATA:ephemeral': parsed_args.ephemeral,
                'swap': parsed_args.swap,
                'os-flavor-access:is_public': parsed_args.public}
        if parsed_args.id:
            body['id'] = parsed_args.id
        flavor = common.request(compute, 'post', '/flavors',
                                json={'flavor': body}).json()['flavor']

        specs = {common.VCPUS_MAX_SPEC: str(parsed_args.vcpus_max)}
        if parsed_args.placement:
            specs[common.VCPUS_PLACEMENT_SPEC] = parsed_args.placement
        try:
            common.request(compute, 'post',
                           '/flavors/%s/os-extra_specs' % flavor['id'],
                           json={'extra_specs': specs})
            for project_id in project_ids:
                common.request(
                    compute, 'post', '/flavors/%s/action' % flavor['id'],
                    json={'addTenantAccess': {'tenant': project_id}})
        except Exception:
            # never leave a "half vertical" flavor behind
            LOG.debug('Deleting the incomplete flavor %s', flavor['id'])
            common.request(compute, 'delete', '/flavors/%s' % flavor['id'])
            raise
        return _show(common.find_flavor(compute, flavor['id']))


class ListVerticalFlavor(command.Lister):
    """List vertical flavors (public and private)."""

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument('--long', action='store_true',
                            help='Also show disks and visibility')
        return parser

    def take_action(self, parsed_args):
        compute = self.app.client_manager.vertical_scaling
        rows = [_row(f) for f in common.list_flavors(compute)
                if common.vcpus_max(f)]
        columns = ['id', 'name', 'vcpus_min', 'vcpus_max', 'placement',
                   'ram']
        headers = ['ID', 'Name', 'vCPUs Min', 'vCPUs Max', 'Placement',
                   'RAM']
        if parsed_args.long:
            columns += ['disk', 'ephemeral', 'swap', 'is_public']
            headers += ['Disk', 'Ephemeral', 'Swap', 'Is Public']
        rows.sort(key=lambda r: r['name'])
        return headers, (tuple(r[c] for c in columns) for r in rows)


class ShowVerticalFlavor(command.ShowOne):
    """Show the vCPU limits of a flavor."""

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument('flavor', metavar='<flavor>',
                            help='Flavor (name or ID)')
        return parser

    def take_action(self, parsed_args):
        compute = self.app.client_manager.vertical_scaling
        return _show(common.find_flavor(compute, parsed_args.flavor))


class SetVerticalFlavor(command.Command):
    """Change the vCPU maximum or Placement strategy of a flavor.

    Turns a static flavor into a vertical one when --vcpus-max is given.
    Existing servers keep the limits they were created with (nova stores a
    copy of the flavor in each server).
    """

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument('flavor', metavar='<flavor>',
                            help='Flavor (name or ID)')
        parser.add_argument('--vcpus-max', metavar='<vcpus>', type=int,
                            help='Maximum vCPUs live (hw:vcpus_max); must be '
                                 'greater than the flavor vcpus')
        placement = parser.add_mutually_exclusive_group()
        _add_placement_arg(placement)
        placement.add_argument(
            '--default-placement', action='store_true',
            help='Remove hw:vcpus_placement (use the nova.conf default)')
        return parser

    def take_action(self, parsed_args):
        if not (parsed_args.vcpus_max or parsed_args.placement or
                parsed_args.default_placement):
            raise exceptions.CommandError(
                'Nothing to change: use --vcpus-max, --placement or '
                '--default-placement.')
        compute = self.app.client_manager.vertical_scaling
        flavor = common.find_flavor(compute, parsed_args.flavor)
        specs = {}
        if parsed_args.vcpus_max:
            specs[common.VCPUS_MAX_SPEC] = str(parsed_args.vcpus_max)
        if parsed_args.placement:
            specs[common.VCPUS_PLACEMENT_SPEC] = parsed_args.placement
        if specs:
            # nova validates the whole flavor (max > vcpus, no pinning...)
            common.request(compute, 'post',
                           '/flavors/%s/os-extra_specs' % flavor['id'],
                           json={'extra_specs': specs})
        if (parsed_args.default_placement and common.VCPUS_PLACEMENT_SPEC in
                (flavor.get('extra_specs') or {})):
            common.request(compute, 'delete',
                           '/flavors/%s/os-extra_specs/%s'
                           % (flavor['id'], common.VCPUS_PLACEMENT_SPEC))
