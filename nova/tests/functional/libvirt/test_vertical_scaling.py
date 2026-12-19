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

"""End-to-end tests of vertical scaling (live vCPU change) with the libvirt
driver on top of the fake libvirt: scheduling with the hotplug trait,
domain XML, the setVcpus action, Placement accounting and quota.
"""

from nova.tests.fixtures import libvirt as fakelibvirt
from nova.tests.functional.api import client
from nova.tests.functional.libvirt import base


class VerticalScalingTest(base.ServersTestBase):

    ADMIN_API = True
    microversion = '2.105'

    def setUp(self):
        super().setUp()
        # one VCPU in Placement per host CPU, so capacity is easy to reason
        self.flags(cpu_allocation_ratio=1.0)
        self.hostname = self.start_compute(
            host_info=fakelibvirt.HostInfo(cpu_nodes=1, cpu_sockets=1,
                                           cpu_cores=8, cpu_threads=1))
        self.rp_uuid = self.compute_rp_uuids[self.hostname]
        self.flavor_id = self._create_flavor(
            vcpu=2, extra_spec={'hw:vcpus_max': '6'})

    # helpers

    def _domain(self, server):
        conn = self.computes[self.hostname].driver._host.get_connection()
        return conn.lookupByUUIDString(server['id'])

    def _vcpu_allocation(self, server):
        allocs = self._get_allocations_by_server_uuid(server['id'])
        return allocs[self.rp_uuid]['resources']['VCPU']

    def _set_vcpus(self, server, vcpus):
        self.api.post_server_action(server['id'],
                                    {'setVcpus': {'vcpus': vcpus}})
        return self._wait_for_server_parameter(
            server, {'OS-EXT-STS:task_state': None, 'status': 'ACTIVE'})

    def _assert_vcpus(self, server, current):
        server = self.api.get_server(server['id'])
        self.assertEqual(current, server['vcpus_current'])
        self.assertEqual(2, server['vcpus_min'])
        self.assertEqual(6, server['vcpus_max'])
        self.assertEqual(current, self._vcpu_allocation(server))
        dom = self._domain(server)
        self.assertEqual(current, dom.vcpusFlags(0))
        self.assertEqual(
            6, dom.vcpusFlags(fakelibvirt.VIR_DOMAIN_VCPU_MAXIMUM))

    # tests

    def test_host_reports_hotplug_trait(self):
        self.assertIn('CUSTOM_VCPU_HOTPLUG',
                      self._get_provider_traits(self.rp_uuid))

    def test_boot_with_minimum(self):
        server = self._create_server(flavor_id=self.flavor_id,
                                     networks='none')
        self._assert_vcpus(server, 2)
        self.assertIn('current="2"', self._domain(server).XMLDesc(0))

    def test_grow_and_shrink(self):
        server = self._create_server(flavor_id=self.flavor_id,
                                     networks='none')
        self._set_vcpus(server, 5)
        self._assert_vcpus(server, 5)
        self._set_vcpus(server, 3)
        self._assert_vcpus(server, 3)
        actions = [a['action']
                   for a in self.api.get_instance_actions(server['id'])]
        self.assertEqual(2, actions.count('set_vcpus'))

    def test_hard_reboot_keeps_current(self):
        server = self._create_server(flavor_id=self.flavor_id,
                                     networks='none')
        self._set_vcpus(server, 4)
        self._reboot_server(server, hard=True)
        self._assert_vcpus(server, 4)

    def test_out_of_range(self):
        server = self._create_server(flavor_id=self.flavor_id,
                                     networks='none')
        for vcpus in (1, 7):
            ex = self.assertRaises(
                client.OpenStackApiException, self.api.post_server_action,
                server['id'], {'setVcpus': {'vcpus': vcpus}})
            self.assertEqual(400, ex.response.status_code)
        self._assert_vcpus(server, 2)

    def test_static_flavor_refused(self):
        static = self._create_flavor(vcpu=2)
        server = self._create_server(flavor_id=static, networks='none')
        self.assertIsNone(server['vcpus_max'])
        ex = self.assertRaises(
            client.OpenStackApiException, self.api.post_server_action,
            server['id'], {'setVcpus': {'vcpus': 3}})
        self.assertEqual(400, ex.response.status_code)

    def test_grow_fails_when_host_is_full(self):
        server = self._create_server(flavor_id=self.flavor_id,
                                     networks='none')
        inventory = self._get_provider_inventory(self.rp_uuid)['VCPU']
        free = inventory['total'] - inventory['reserved'] - 2
        # leave only one free VCPU on the host
        filler = self._create_flavor(vcpu=free - 1)
        self._create_server(flavor_id=filler, networks='none')

        ex = self.assertRaises(
            client.OpenStackApiException, self.api.post_server_action,
            server['id'], {'setVcpus': {'vcpus': 4}})
        self.assertEqual(409, ex.response.status_code)
        # nothing changed and the server is usable
        self._assert_vcpus(server, 2)
        self._set_vcpus(server, 3)
        self._assert_vcpus(server, 3)

    def test_grow_fails_over_cores_quota(self):
        server = self._create_server(flavor_id=self.flavor_id,
                                     networks='none')
        self.admin_api.update_quota({'cores': 4},
                                    project_id=self.api.project_id)
        ex = self.assertRaises(
            client.OpenStackApiException, self.api.post_server_action,
            server['id'], {'setVcpus': {'vcpus': 5}})
        self.assertEqual(409, ex.response.status_code)
        self._set_vcpus(server, 4)
        self._assert_vcpus(server, 4)

    def test_strategy_max_allocates_ceiling(self):
        flavor = self._create_flavor(
            vcpu=2, extra_spec={'hw:vcpus_max': '6',
                                'hw:vcpus_placement': 'max'})
        server = self._create_server(flavor_id=flavor, networks='none')
        self.assertEqual(6, self._vcpu_allocation(server))
        self._set_vcpus(server, 4)
        server = self.api.get_server(server['id'])
        self.assertEqual(4, server['vcpus_current'])
        self.assertEqual(6, self._vcpu_allocation(server))

    def test_invalid_vertical_flavor_refused(self):
        flavor = self._create_flavor(vcpu=2)
        ex = self.assertRaises(
            client.OpenStackApiException,
            self.admin_api.post_extra_spec, flavor,
            {'extra_specs': {'hw:vcpus_max': '2'}})
        self.assertEqual(400, ex.response.status_code)
        ex = self.assertRaises(
            client.OpenStackApiException,
            self.admin_api.post_extra_spec, flavor,
            {'extra_specs': {'hw:vcpus_max': '4',
                             'hw:cpu_policy': 'dedicated'}})
        self.assertEqual(400, ex.response.status_code)
