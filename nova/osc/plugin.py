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

"""OpenStackClient plugin entry point for vertical scaling commands."""

import logging

LOG = logging.getLogger(__name__)

API_NAME = 'vertical_scaling'
API_VERSION_OPTION = 'os_vertical_scaling_api_version'
DEFAULT_API_VERSION = '1'
API_VERSIONS = {'1': 'openstack.compute.v2._proxy.Proxy'}


def make_client(instance):
    """Return the openstacksdk compute proxy of the CLI session.

    The commands call the compute API directly with microversion 2.105,
    which python-openstackclient and openstacksdk do not know.
    """
    LOG.debug('Using the SDK compute proxy for vertical scaling commands')
    return instance.sdk_connection.compute


def build_option_parser(parser):
    """Hook to add global options (none needed besides the version)."""
    parser.add_argument(
        '--os-vertical-scaling-api-version',
        metavar='<vertical-scaling-api-version>',
        default=DEFAULT_API_VERSION,
        help='Vertical scaling commands version (only "1")')
    return parser
