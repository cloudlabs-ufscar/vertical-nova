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

from keystoneauth1 import loading as ks_loading
from oslo_config import cfg

from nova.conf import utils as confutils

DEFAULT_SERVICE_TYPE = 'compute'

autocare_group = cfg.OptGroup(
    'autocare',
    title='Autocare options',
    help="""
Autocare: nova-compute scales the vCPUs of its instances by itself.

The decisions come from sleepcycle (``sleepcycle scale --listen``), which
runs on the compute node, measures every VM from the host with eBPF and,
every second, decides UP, DOWN or HOLD for each one. nova-compute reads
each VM's last UP/DOWN from sleepcycle's ``GET /actions`` and applies it,
through the normal ``setVcpus`` path (quota, Placement claim, instance
action ``set_vcpus``, notifications), to the instances of this host that
have Autocare on: instance metadata ``autocare=true`` (see ``metadata_key``)
and a vertical flavor (``hw:vcpus_max``).

The changes are made through the compute REST API (microversion 2.105),
exactly as a user would, with the keystone credentials of this group (for
example the ``nova`` service user, which has the admin role): the
instance's project quota and Placement are checked and the
``set_vcpus`` instance action records the user that applied it.
""")

autocare_opts = [
    cfg.BoolOpt('enabled',
        default=False,
        help="""
Apply sleepcycle's decisions to the instances with Autocare on.

When disabled, nova-compute does not contact sleepcycle at all.
"""),
    cfg.URIOpt('sleepcycle_url',
        default='http://127.0.0.1:9102',
        schemes=['http'],
        help="""
Base URL of the sleepcycle HTTP API on this compute node
(``sleepcycle scale --listen``). nova-compute reads ``<url>/actions``.
"""),
    cfg.FloatOpt('poll_interval',
        default=1.0,
        min=0.2,
        help="""
Seconds between two reads of sleepcycle's ``/actions``. Each VM's last
action stays there until the next one, so no decision is lost between two
reads; ``max_action_age`` bounds how late it may be applied.
"""),
    cfg.FloatOpt('max_action_age',
        default=5.0,
        min=1.0,
        help="""
Seconds after which a decision is stale and is not applied (for example
one taken while nova-compute was down).
"""),
    cfg.FloatOpt('http_timeout',
        default=2.0,
        min=0.1,
        help="Timeout, in seconds, of each request to sleepcycle."),
    cfg.StrOpt('metadata_key',
        default='autocare',
        help="""
Instance metadata key that turns Autocare on for an instance. Values
``true``, ``yes``, ``on`` and ``1`` (any case) mean on; anything else, or
no key, means off. For example::

    openstack server set --property autocare=true <server>
"""),
    cfg.IntOpt('instance_refresh_interval',
        default=10,
        min=1,
        help="""
Seconds between two reads of this host's instances from the database
(their names, Autocare flag and flavors). The instance is always read
again right before a change is applied.
"""),
    cfg.StrOpt('metrics_listen',
        default='127.0.0.1:9103',
        help="""
``host:port`` where nova-compute serves the Autocare metrics in the
Prometheus text format at ``/metrics`` (applied, refused and skipped
decisions, instances with Autocare, sleepcycle reachability). Empty
disables it. The endpoint has no authentication: keep it on 127.0.0.1 or
on a trusted network.
"""),
]


def register_opts(conf):
    conf.register_group(autocare_group)
    conf.register_opts(autocare_opts, group=autocare_group)
    confutils.register_ksa_opts(conf, autocare_group, DEFAULT_SERVICE_TYPE)


def list_opts():
    return {
        autocare_group: (
            autocare_opts +
            ks_loading.get_session_conf_options() +
            ks_loading.get_auth_common_conf_options() +
            ks_loading.get_auth_plugin_conf_options('password') +
            ks_loading.get_auth_plugin_conf_options('v3password') +
            confutils.get_ksa_adapter_opts(DEFAULT_SERVICE_TYPE))
    }
