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

"""Unit tests for vertical scaling (live vCPU change, hw:vcpus_max)."""

from unittest import mock

import fixtures
import os_resource_classes as orc
from oslo_utils.fixture import uuidsentinel as uuids
from oslo_utils import timeutils

from nova.compute import api as compute_api
from nova.compute import instance_actions
from nova.compute import manager as compute_manager
from nova.compute import task_states
from nova.compute import utils as compute_utils
from nova.compute import vm_states
from nova import context
from nova import exception
from nova import objects
from nova.objects import fields
from nova.scheduler import utils as scheduler_utils
from nova import test
from nova.tests import fixtures as nova_fixtures
from nova.tests.fixtures import libvirt as fakelibvirt
from nova.tests.unit import fake_instance
from nova.virt import hardware
from nova.virt.libvirt import config as vconfig
from nova.virt.libvirt import driver as libvirt_driver
from nova.virt.libvirt import guest as libvirt_guest


def _flavor(vcpus=2, extra_specs=None, **kw):
    values = dict(id=1, flavorid='f1', name='vertical', vcpus=vcpus,
                  memory_mb=1024, root_gb=1, ephemeral_gb=0, swap=0,
                  extra_specs=extra_specs or {})
    values.update(kw)
    return objects.Flavor(**values)


def _vertical(vcpus=2, vcpus_max=8, **extra):
    specs = {'hw:vcpus_max': str(vcpus_max)}
    specs.update(extra)
    return _flavor(vcpus=vcpus, extra_specs=specs)


def _instance(ctxt, **kw):
    kw.setdefault('system_metadata', {})
    kw.setdefault('expected_attrs', ['system_metadata'])
    return fake_instance.fake_instance_obj(ctxt, **kw)


def _image(**props):
    return objects.ImageMeta.from_dict({'properties': props})


class VerticalHardwareTestCase(test.NoDBTestCase):

    def test_get_vcpus_max_static(self):
        self.assertIsNone(hardware.get_vcpus_max(_flavor()))

    def test_get_vcpus_max_not_above_vcpus(self):
        self.assertIsNone(hardware.get_vcpus_max(_vertical(4, 4)))

    def test_get_vcpus_max_vertical(self):
        self.assertEqual(8, hardware.get_vcpus_max(_vertical(2, 8)))

    def test_get_vcpus_max_extra_specs_not_loaded(self):
        flavor = objects.Flavor(vcpus=2)
        self.assertIsNone(hardware.get_vcpus_max(flavor))

    def test_get_vcpus_max_image_lowers(self):
        self.assertEqual(
            4, hardware.get_vcpus_max(_vertical(2, 8), _image(hw_vcpus_max=4)))

    def test_get_vcpus_max_image_cannot_raise(self):
        self.assertEqual(
            8, hardware.get_vcpus_max(_vertical(2, 8),
                                      _image(hw_vcpus_max=16)))

    def test_get_vcpus_max_image_disables(self):
        self.assertIsNone(
            hardware.get_vcpus_max(_vertical(2, 8), _image(hw_vcpus_max=2)))

    def test_get_vcpus_max_invalid(self):
        self.assertRaises(exception.VerticalFlavorInvalid,
                          hardware.get_vcpus_max,
                          _flavor(extra_specs={'hw:vcpus_max': 'lots'}))

    def test_placement_strategy_default_and_override(self):
        self.assertEqual('current',
                         hardware.get_vcpus_placement_strategy(_vertical()))
        self.flags(vcpus_placement_strategy='max', group='compute')
        self.assertEqual('max',
                         hardware.get_vcpus_placement_strategy(_vertical()))
        self.assertEqual('current', hardware.get_vcpus_placement_strategy(
            _vertical(**{'hw:vcpus_placement': 'current'})))

    def test_get_vcpus_allocation(self):
        self.assertEqual(2, hardware.get_vcpus_allocation(_flavor(vcpus=2)))
        flavor = _vertical(2, 8)
        self.assertEqual(2, hardware.get_vcpus_allocation(flavor))
        self.assertEqual(5, hardware.get_vcpus_allocation(flavor, None, 5))
        self.assertEqual(8, hardware.get_vcpus_allocation(flavor, None, 50))
        self.assertEqual(2, hardware.get_vcpus_allocation(flavor, None, 1))
        flavor = _vertical(2, 8, **{'hw:vcpus_placement': 'max'})
        self.assertEqual(8, hardware.get_vcpus_allocation(flavor, None, 3))

    def test_get_vcpus_current(self):
        ctxt = context.get_admin_context()
        inst = _instance(
            ctxt, flavor=_vertical(2, 8), vcpus=5)
        self.assertEqual(5, hardware.get_vcpus_current(inst))
        inst.vcpus = 20
        self.assertEqual(8, hardware.get_vcpus_current(inst))
        inst.vcpus = 1
        self.assertEqual(2, hardware.get_vcpus_current(inst))
        static = _instance(
            ctxt, flavor=_flavor(vcpus=3), vcpus=5)
        self.assertEqual(3, hardware.get_vcpus_current(static))

    def test_validate_static_ok(self):
        hardware.validate_vertical_flavor(_flavor())
        hardware.validate_vertical_flavor(
            _flavor(extra_specs={'hw:cpu_policy': 'dedicated'}))

    def test_validate_vertical_ok(self):
        hardware.validate_vertical_flavor(
            _vertical(2, 8, **{'hw:vcpus_placement': 'max',
                               'hw:numa_nodes': '1',
                               'hw:cpu_cores': '1'}))

    def _assert_invalid(self, flavor, image_meta=None):
        self.assertRaises(exception.VerticalFlavorInvalid,
                          hardware.validate_vertical_flavor,
                          flavor, image_meta)

    def test_validate_invalid(self):
        self._assert_invalid(_vertical(4, 4))
        self._assert_invalid(_vertical(4, 2))
        self._assert_invalid(_flavor(
            extra_specs={'hw:vcpus_placement': 'max'}))
        self._assert_invalid(_vertical(**{'hw:vcpus_placement': 'some'}))
        self._assert_invalid(_vertical(**{'hw:cpu_policy': 'dedicated'}))
        self._assert_invalid(_vertical(**{'hw:cpu_policy': 'mixed'}))
        self._assert_invalid(_vertical(**{'resources:PCPU': '2'}))
        self._assert_invalid(_vertical(**{'hw:numa_nodes': '2'}))
        self._assert_invalid(_vertical(**{'hw:cpu_realtime': 'yes'}))
        self._assert_invalid(_vertical(**{'hw:cpu_cores': '2'}))
        self._assert_invalid(_vertical(**{'hw:cpu_threads': '2'}))
        self._assert_invalid(_vertical(), _image(hw_cpu_policy='dedicated'))
        self._assert_invalid(_vertical(), _image(hw_numa_nodes=2))
        self._assert_invalid(_vertical(2, 8), _image(hw_vcpus_max=1))

    def test_validate_max_vcpus_per_instance(self):
        self.flags(max_vcpus_per_instance=4, group='compute')
        self._assert_invalid(_vertical(2, 8))
        hardware.validate_vertical_flavor(_vertical(2, 4))

    def test_topology_vertical_is_one_vcpu_per_socket(self):
        topo = hardware.get_best_cpu_topology(_vertical(2, 8), _image())
        self.assertEqual((8, 1, 1),
                         (topo.sockets, topo.cores, topo.threads))

    def test_topology_static_unchanged(self):
        topo = hardware.get_best_cpu_topology(_flavor(vcpus=4), _image())
        self.assertEqual(4, topo.sockets * topo.cores * topo.threads)


class VerticalLibvirtConfigTestCase(test.NoDBTestCase):

    def _guest(self, vcpus, current=None):
        obj = vconfig.LibvirtConfigGuest()
        obj.virt_type = 'kvm'
        obj.memory = 1024 * 1024
        obj.name = 'demo'
        obj.uuid = uuids.instance
        obj.os_type = 'hvm'
        obj.vcpus = vcpus
        obj.vcpus_current = current
        return obj

    def test_vcpu_current_attribute(self):
        xml = self._guest(8, 3).to_xml()
        self.assertIn('<vcpu current="3">8</vcpu>', xml)

    def test_vcpu_static_unchanged(self):
        self.assertIn('<vcpu>4</vcpu>', self._guest(4).to_xml())
        # current equal to the ceiling is the static form
        self.assertIn('<vcpu>4</vcpu>', self._guest(4, 4).to_xml())

    def test_vcpu_current_with_cpuset(self):
        obj = self._guest(8, 2)
        obj.cpuset = set([0, 1])
        self.assertIn('<vcpu cpuset="0-1" current="2">8</vcpu>',
                      obj.to_xml())

    def test_parse_vcpu_current(self):
        obj = vconfig.LibvirtConfigGuest()
        obj.parse_str(self._guest(8, 3).to_xml())
        self.assertEqual(8, obj.vcpus)
        self.assertEqual(3, obj.vcpus_current)

    def test_extend_numa_cell_for_vcpus_max(self):
        cell = vconfig.LibvirtConfigGuestCPUNUMACell()
        cell.id = 0
        cell.cpus = set([0, 1])
        cell.memory = 1024
        numa = vconfig.LibvirtConfigGuestCPUNUMA()
        numa.cells = [cell]
        config = libvirt_driver.GuestNumaConfig(None, None, numa, None)
        libvirt_driver.LibvirtDriver._extend_guest_numa_config_for_vcpus_max(
            config, 6)
        self.assertEqual(set(range(6)), cell.cpus)

    def test_extend_numa_two_cells_refused(self):
        cells = []
        for i in range(2):
            cell = vconfig.LibvirtConfigGuestCPUNUMACell()
            cell.id = i
            cell.cpus = set([i])
            cells.append(cell)
        numa = vconfig.LibvirtConfigGuestCPUNUMA()
        numa.cells = cells
        config = libvirt_driver.GuestNumaConfig(None, None, numa, None)
        self.assertRaises(
            exception.VerticalFlavorInvalid,
            libvirt_driver.LibvirtDriver.
            _extend_guest_numa_config_for_vcpus_max, config, 6)

    def test_extend_numa_without_numa_is_noop(self):
        config = libvirt_driver.GuestNumaConfig(None, None, None, None)
        libvirt_driver.LibvirtDriver._extend_guest_numa_config_for_vcpus_max(
            config, 6)


class VerticalLibvirtGuestTestCase(test.NoDBTestCase):

    def setUp(self):
        super().setUp()
        self.useFixture(nova_fixtures.LibvirtFixture())
        self.domain = mock.Mock()
        self.guest = libvirt_guest.Guest(self.domain)

    def test_set_vcpus(self):
        self.guest.set_vcpus(4)
        self.domain.setVcpusFlags.assert_called_once_with(
            4, fakelibvirt.VIR_DOMAIN_AFFECT_LIVE |
            fakelibvirt.VIR_DOMAIN_AFFECT_CONFIG)

    def test_get_vcpus_count(self):
        self.domain.vcpusFlags.return_value = 3
        self.assertEqual(3, self.guest.get_vcpus_count())
        self.domain.vcpusFlags.assert_called_with(
            fakelibvirt.VIR_DOMAIN_AFFECT_LIVE)
        self.guest.get_vcpus_count(maximum=True)
        self.domain.vcpusFlags.assert_called_with(
            fakelibvirt.VIR_DOMAIN_AFFECT_LIVE |
            fakelibvirt.VIR_DOMAIN_VCPU_MAXIMUM)

    def test_fake_domain_hotplug_rules(self):
        # The libvirt fixture mirrors the lab behaviour: boot vCPUs cannot
        # be unplugged and the ceiling cannot be exceeded.
        conn = fakelibvirt.Connection('qemu:///system')
        dom = fakelibvirt.Domain(conn,
            '<domain type="kvm"><name>d</name><memory>1024</memory>'
            '<vcpu current="2">8</vcpu><os><type>hvm</type></os>'
            '<devices/></domain>')
        dom.setVcpusFlags(5, fakelibvirt.VIR_DOMAIN_AFFECT_LIVE)
        self.assertEqual(5, dom.vcpusFlags(0))
        self.assertEqual(8, dom.vcpusFlags(
            fakelibvirt.VIR_DOMAIN_VCPU_MAXIMUM))
        self.assertRaises(fakelibvirt.libvirtError, dom.setVcpusFlags, 1, 0)
        self.assertRaises(fakelibvirt.libvirtError, dom.setVcpusFlags, 9, 0)


class VerticalSchedulerTestCase(test.NoDBTestCase):

    def _resources(self, flavor, image=None):
        spec = objects.RequestSpec(flavor=flavor, is_bfv=False,
                                   image=image or _image())
        return scheduler_utils.ResourceRequest.from_request_spec(spec)

    def test_static_flavor_unchanged(self):
        req = self._resources(_flavor(vcpus=2))
        self.assertEqual(2, req.merged_resources()[orc.VCPU])
        self.assertNotIn(hardware.VCPU_HOTPLUG_TRAIT,
                         req.all_required_traits)

    def test_vertical_current_allocates_min_and_requires_trait(self):
        req = self._resources(_vertical(2, 8))
        self.assertEqual(2, req.merged_resources()[orc.VCPU])
        self.assertIn(hardware.VCPU_HOTPLUG_TRAIT, req.all_required_traits)

    def test_vertical_max_allocates_max(self):
        req = self._resources(
            _vertical(2, 8, **{'hw:vcpus_placement': 'max'}))
        self.assertEqual(8, req.merged_resources()[orc.VCPU])

    def test_explicit_resources_vcpu_wins(self):
        req = self._resources(_vertical(2, 8, **{'resources:VCPU': '6'}))
        self.assertEqual(6, req.merged_resources()[orc.VCPU])

    def test_request_current_vcpus(self):
        ctxt = context.get_admin_context()
        flavor = _vertical(2, 8)
        inst = _instance(ctxt, flavor=flavor, vcpus=5)
        spec = objects.RequestSpec(flavor=flavor, is_bfv=False,
                                   image=_image())
        with scheduler_utils.request_current_vcpus(spec, inst):
            res = scheduler_utils.ResourceRequest.from_request_spec(spec)
            self.assertEqual(5, res.merged_resources()[orc.VCPU])
        # the original flavor is back and untouched
        self.assertIs(flavor, spec.flavor)
        self.assertNotIn('resources:VCPU', flavor.extra_specs)

    def test_request_current_vcpus_noop(self):
        ctxt = context.get_admin_context()
        flavor = _vertical(2, 8)
        inst = _instance(ctxt, flavor=flavor, vcpus=2)
        spec = objects.RequestSpec(flavor=flavor, is_bfv=False)
        with scheduler_utils.request_current_vcpus(spec, inst):
            self.assertIs(flavor, spec.flavor)


class SetVcpuAllocationTestCase(test.NoDBTestCase):

    def setUp(self):
        super().setUp()
        self.ctxt = context.get_admin_context()
        self.instance = _instance(
            self.ctxt, flavor=_vertical(2, 8), vcpus=2)
        self.client = mock.Mock()
        self.client.get_allocs_for_consumer.return_value = {
            'allocations': {
                uuids.cn: {'generation': 3,
                           'resources': {'VCPU': 2, 'MEMORY_MB': 1024}},
            },
            'consumer_generation': 7,
            'project_id': 'p', 'user_id': 'u',
        }

    def test_set(self):
        self.client.put_allocations.return_value = True
        old = compute_utils.set_vcpu_allocation(
            self.ctxt, self.client, self.instance, 4)
        self.assertEqual(2, old)
        self.client.put_allocations.assert_called_once_with(
            self.ctxt, self.instance.uuid, {
                'allocations': {
                    uuids.cn: {'resources': {'VCPU': 4, 'MEMORY_MB': 1024}}},
                'consumer_generation': 7,
                'project_id': 'p', 'user_id': 'u'})

    def test_same_value_noop(self):
        self.assertEqual(2, compute_utils.set_vcpu_allocation(
            self.ctxt, self.client, self.instance, 2))
        self.client.put_allocations.assert_not_called()

    def test_no_capacity(self):
        self.client.put_allocations.return_value = False
        self.assertRaises(exception.VCPUAllocationFailed,
                          compute_utils.set_vcpu_allocation,
                          self.ctxt, self.client, self.instance, 8)

    def test_generation_conflict_retried_once(self):
        self.client.put_allocations.side_effect = [
            exception.AllocationUpdateFailed(consumer_uuid='x', error='e'),
            True]
        compute_utils.set_vcpu_allocation(
            self.ctxt, self.client, self.instance, 4)
        self.assertEqual(2, self.client.put_allocations.call_count)

    def test_generation_conflict_twice(self):
        self.client.put_allocations.side_effect = (
            exception.AllocationUpdateFailed(consumer_uuid='x', error='e'))
        self.assertRaises(exception.VCPUAllocationFailed,
                          compute_utils.set_vcpu_allocation,
                          self.ctxt, self.client, self.instance, 4)

    def test_no_vcpu_provider(self):
        self.client.get_allocs_for_consumer.return_value = {
            'allocations': {}, 'consumer_generation': 1}
        self.assertRaises(exception.VCPUAllocationFailed,
                          compute_utils.set_vcpu_allocation,
                          self.ctxt, self.client, self.instance, 4)


class ComputeAPISetVcpusTestCase(test.NoDBTestCase):

    def setUp(self):
        super().setUp()
        self.ctxt = context.RequestContext('u', 'p')
        self.api = compute_api.API()
        self.api.compute_rpcapi = mock.Mock()
        self.instance = _instance(
            self.ctxt, flavor=_vertical(2, 8), vcpus=2,
            vm_state=vm_states.ACTIVE, task_state=None,
            launched_at=timeutils.utcnow(), project_id='p', user_id='u')
        self.useFixture(fixtures.MockPatchObject(self.instance, 'save'))
        self.real_check_quota = compute_api.API._check_quota_for_vcpus
        patcher = mock.patch.object(self.api, '_record_action_start')
        self.mock_action = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(compute_utils, 'set_vcpu_allocation')
        self.mock_alloc = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(compute_api.API, '_check_quota_for_vcpus')
        self.mock_quota = patcher.start()
        self.addCleanup(patcher.stop)

    def test_grow(self):
        self.api.set_vcpus(self.ctxt, self.instance, 4)
        self.mock_quota.assert_called_once_with(self.ctxt, self.instance, 2)
        self.mock_alloc.assert_called_once_with(
            self.ctxt, mock.ANY, self.instance, 4)
        self.assertEqual(task_states.SETTING_VCPUS, self.instance.task_state)
        self.mock_action.assert_called_once_with(
            self.ctxt, self.instance, instance_actions.SET_VCPUS)
        self.api.compute_rpcapi.set_vcpus.assert_called_once_with(
            self.ctxt, instance=self.instance, vcpus=4, vcpus_old=2)

    def test_shrink_releases_later(self):
        self.instance.vcpus = 6
        self.api.set_vcpus(self.ctxt, self.instance, 3)
        self.mock_quota.assert_not_called()
        self.mock_alloc.assert_not_called()
        self.api.compute_rpcapi.set_vcpus.assert_called_once_with(
            self.ctxt, instance=self.instance, vcpus=3, vcpus_old=6)

    def test_grow_strategy_max_does_not_touch_placement(self):
        self.instance.flavor = _vertical(
            2, 8, **{'hw:vcpus_placement': 'max'})
        self.api.set_vcpus(self.ctxt, self.instance, 8)
        self.mock_quota.assert_called_once_with(self.ctxt, self.instance, 6)
        self.mock_alloc.assert_not_called()

    def test_not_vertical(self):
        self.instance.flavor = _flavor(vcpus=2)
        self.assertRaises(exception.InstanceNotVertical,
                          self.api.set_vcpus, self.ctxt, self.instance, 3)
        self.api.compute_rpcapi.set_vcpus.assert_not_called()

    def test_out_of_range(self):
        for vcpus in (1, 9):
            self.assertRaises(exception.VCPUsOutOfRange,
                              self.api.set_vcpus, self.ctxt, self.instance,
                              vcpus)
        self.api.compute_rpcapi.set_vcpus.assert_not_called()

    def test_invalid_state(self):
        self.instance.vm_state = vm_states.STOPPED
        self.assertRaises(exception.InstanceInvalidState,
                          self.api.set_vcpus, self.ctxt, self.instance, 4)
        self.instance.vm_state = vm_states.ACTIVE
        self.instance.task_state = task_states.REBOOTING
        self.assertRaises(exception.InstanceInvalidState,
                          self.api.set_vcpus, self.ctxt, self.instance, 4)

    def test_no_capacity_resets_task_state(self):
        self.mock_alloc.side_effect = exception.VCPUAllocationFailed(
            instance_uuid=self.instance.uuid, vcpus=8, reason='full')
        self.assertRaises(exception.VCPUAllocationFailed,
                          self.api.set_vcpus, self.ctxt, self.instance, 8)
        self.assertIsNone(self.instance.task_state)
        self.api.compute_rpcapi.set_vcpus.assert_not_called()
        self.mock_action.assert_not_called()

    def test_over_quota_resets_task_state(self):
        self.mock_quota.side_effect = exception.OverQuota(overs='cores')
        self.assertRaises(exception.OverQuota,
                          self.api.set_vcpus, self.ctxt, self.instance, 8)
        self.assertIsNone(self.instance.task_state)
        self.mock_alloc.assert_not_called()

    def test_rpc_failure_gives_back_allocation(self):
        self.api.compute_rpcapi.set_vcpus.side_effect = (
            exception.UnsupportedRPCVersion(api='set_vcpus', required='6.6'))
        self.assertRaises(exception.UnsupportedRPCVersion,
                          self.api.set_vcpus, self.ctxt, self.instance, 4)
        self.assertEqual([mock.call(self.ctxt, mock.ANY, self.instance, 4),
                          mock.call(self.ctxt, mock.ANY, self.instance, 2)],
                         self.mock_alloc.call_args_list)
        self.assertIsNone(self.instance.task_state)

    @mock.patch('nova.objects.Quotas.check_deltas')
    def test_quota_check_legacy(self, mock_check):
        self.real_check_quota(self.ctxt, self.instance, 3)
        mock_check.assert_called_once_with(
            self.ctxt, {'cores': 3}, 'p', user_id='u',
            check_project_id='p', check_user_id='u')


class ComputeManagerSetVcpusTestCase(test.NoDBTestCase):

    def setUp(self):
        super().setUp()
        self.flags(compute_driver='fake.SmallFakeDriver')
        self.compute = compute_manager.ComputeManager()
        self.ctxt = context.get_admin_context()
        self.instance = _instance(
            self.ctxt, flavor=_vertical(2, 8), vcpus=2,
            vm_state=vm_states.ACTIVE,
            task_state=task_states.SETTING_VCPUS)
        self.useFixture(fixtures.MockPatchObject(self.instance, 'save'))
        patcher = mock.patch.object(compute_utils, 'set_vcpu_allocation')
        self.mock_alloc = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(compute_utils,
                                    'notify_about_instance_set_vcpus')
        self.mock_notify = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.compute.driver, 'set_vcpus')
        self.mock_driver = patcher.start()
        self.addCleanup(patcher.stop)

    def _call(self, vcpus, old):
        # unwrap the decorators that need a DB (instance actions/faults)
        manager_fn = compute_manager.ComputeManager.set_vcpus
        while hasattr(manager_fn, '__wrapped__'):
            manager_fn = manager_fn.__wrapped__
        return manager_fn(self.compute, self.ctxt, self.instance, vcpus, old)

    def test_grow(self):
        self._call(4, 2)
        self.mock_driver.assert_called_once_with(self.instance, 4)
        self.assertEqual(4, self.instance.vcpus)
        self.assertIsNone(self.instance.task_state)
        # the API claimed already; nothing to release
        self.mock_alloc.assert_not_called()
        self.assertEqual(
            [fields.NotificationPhase.START, fields.NotificationPhase.END],
            [c[0][3] for c in self.mock_notify.call_args_list])

    def test_shrink_releases_after_unplug(self):
        self.instance.vcpus = 6
        self._call(3, 6)
        self.mock_driver.assert_called_once_with(self.instance, 3)
        self.mock_alloc.assert_called_once_with(
            self.ctxt, self.compute.reportclient, self.instance, 3)
        self.assertEqual(3, self.instance.vcpus)

    def test_grow_failure_gives_back_allocation(self):
        self.mock_driver.side_effect = exception.InternalError('boom')
        self.assertRaises(exception.InternalError, self._call, 4, 2)
        self.mock_alloc.assert_called_once_with(
            self.ctxt, self.compute.reportclient, self.instance, 2)
        self.assertEqual(2, self.instance.vcpus)
        self.assertEqual(fields.NotificationPhase.ERROR,
                         self.mock_notify.call_args_list[-1][0][3])

    def test_shrink_release_failure_is_not_fatal(self):
        self.instance.vcpus = 6
        self.mock_alloc.side_effect = exception.VCPUAllocationFailed(
            instance_uuid=self.instance.uuid, vcpus=3, reason='x')
        self._call(3, 6)
        self.assertEqual(3, self.instance.vcpus)

    def test_strategy_max_never_touches_placement(self):
        self.instance.flavor = _vertical(
            2, 8, **{'hw:vcpus_placement': 'max'})
        self.instance.vcpus = 6
        self._call(3, 6)
        self.mock_alloc.assert_not_called()

    def test_reset_vcpus_to_min(self):
        self.instance.vcpus = 6
        self.compute._reset_vcpus_to_min(self.instance)
        self.assertEqual(2, self.instance.vcpus)

    def test_restore_vcpus_from_allocations(self):
        self.instance.vcpus = 2
        self.compute._restore_vcpus_from_allocations(
            self.instance, {uuids.cn: {'resources': {'VCPU': 5}}})
        self.assertEqual(5, self.instance.vcpus)
        self.compute._restore_vcpus_from_allocations(
            self.instance, {uuids.cn: {'resources': {'VCPU': 50}}})
        self.assertEqual(8, self.instance.vcpus)
