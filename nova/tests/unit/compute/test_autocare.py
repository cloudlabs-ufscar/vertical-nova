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

"""Unit tests for nova-compute Autocare (sleepcycle integration)."""

import time
from unittest import mock

from oslo_serialization import jsonutils
from oslo_utils.fixture import uuidsentinel as uuids

from nova.compute import autocare
from nova import context
from nova import objects
from nova import test
from nova.tests.unit import fake_instance

RUN = 1796086444212


def _flavor(vcpus=2, vcpus_max=8):
    specs = {'hw:vcpus_max': str(vcpus_max)} if vcpus_max else {}
    return objects.Flavor(id=1, flavorid='f', name='v', vcpus=vcpus,
                          memory_mb=512, root_gb=1, ephemeral_gb=0, swap=0,
                          extra_specs=specs)


def _action(id=1, action='UP', frm=2, target=3, age=0.5):
    return {'id': id, 'window': 10, 'action': action, 'from': frm,
            'target': target, 'code': 'CONFIRMED_OVERLOAD',
            'timestamp_ms': int((time.time() - age) * 1000)}


def _doc(vms, run=RUN, version=4):
    return {'version': version, 'run': run, 'window': 12, 'vms': vms}


def _vm(name='instance-00000001', action=None):
    return {'name': name, 'pid': 1, 'hotplug': True, 'online': 2,
            'boot': 2, 'total': 8, 'last_action': action}


def _resp(status, body=None):
    resp = mock.Mock(status_code=status)
    resp.text = jsonutils.dumps(body or {})
    return resp


class AutocareTestCase(test.NoDBTestCase):

    def setUp(self):
        super().setUp()
        self.flags(enabled=True, group='autocare')
        self.ctxt = context.get_admin_context()
        self.instance = fake_instance.fake_instance_obj(
            self.ctxt, uuid=uuids.instance, flavor=_flavor(), vcpus=2,
            system_metadata={}, expected_attrs=['system_metadata'],
            locked=False)
        self.instance.metadata = {'autocare': 'true'}
        self.name = self.instance.name
        patcher = mock.patch.object(objects.InstanceList, 'get_by_host',
                                    return_value=[self.instance])
        self.mock_list = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(objects.Instance, 'get_by_uuid',
                                    return_value=self.instance)
        self.mock_get = patcher.start()
        self.addCleanup(patcher.stop)
        self.compute = mock.Mock()
        self.compute.post.return_value = _resp(202)
        self.manager = autocare.AutocareManager('host1', self.compute)
        patcher = mock.patch.object(self.manager, '_fetch_actions')
        self.mock_fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def _poll(self, *actions):
        """First poll sees no action (marks the past), then the given."""
        self.mock_fetch.return_value = _doc([_vm(self.name, None)])
        self.manager.poll()
        for action in actions:
            self.mock_fetch.return_value = _doc([_vm(self.name, action)])
            self.manager.poll()

    def _results(self):
        return {key[3]: n for key, n in self.manager.metrics.actions.items()
                if n}

    def test_counters_start_at_zero(self):
        self._poll()
        actions = self.manager.metrics.actions
        self.assertEqual(2 * len(autocare.RESULTS), len(actions))
        self.assertEqual({0}, set(actions.values()))
        text = self.manager.metrics.render()
        self.assertIn('decision="DOWN",result="applied"} 0', text)

    def test_counters_of_gone_instances_dropped(self):
        self._poll(_action())
        self.mock_list.return_value = []
        self.manager._refresh_instances(self.ctxt)
        # only the counter that was used is kept
        self.assertEqual({'applied': 1}, self._results())
        self.assertEqual(1, len(self.manager.metrics.actions))

    def test_autocare_enabled(self):
        for value, expected in (('true', True), ('Yes', True), ('1', True),
                                ('on', True), ('false', False), ('', False),
                                (None, False)):
            self.instance.metadata = (
                {} if value is None else {'autocare': value})
            self.assertEqual(expected,
                             autocare.autocare_enabled(self.instance))

    def test_apply_up(self):
        self._poll(_action(id=1))
        self.compute.post.assert_called_once_with(
            '/servers/%s/action' % uuids.instance,
            json={'setVcpus': {'vcpus': 3}}, microversion='2.105')
        self.assertEqual({'applied': 1}, self._results())

    def test_each_action_once(self):
        self._poll(_action(id=1), _action(id=1), _action(id=1))
        self.assertEqual(1, self.compute.post.call_count)

    def test_new_id_applied(self):
        self._poll(_action(id=1))
        self.instance.vcpus = 3
        self._poll_more(_action(id=2, frm=3, target=4))
        self.assertEqual(2, self.compute.post.call_count)

    def _poll_more(self, action, run=RUN):
        self.mock_fetch.return_value = _doc([_vm(self.name, action)],
                                            run=run)
        self.manager.poll()

    def test_actions_before_watching_are_not_applied(self):
        self.mock_fetch.return_value = _doc([_vm(self.name, _action(id=7))])
        self.manager.poll()
        self.compute.post.assert_not_called()

    def test_new_sleepcycle_run_resets_ids(self):
        self._poll(_action(id=5))
        self.instance.vcpus = 3
        # sleepcycle restarted: ids start over; first poll of the run only
        # marks what is there
        self.mock_fetch.return_value = _doc(
            [_vm(self.name, _action(id=1, frm=3, target=4))], run=RUN + 1)
        self.manager.poll()
        self.assertEqual(1, self.compute.post.call_count)
        self._poll_more(_action(id=2, frm=3, target=4), run=RUN + 1)
        self.assertEqual(2, self.compute.post.call_count)

    def test_autocare_off(self):
        self.instance.metadata = {}
        self._poll(_action())
        self.compute.post.assert_not_called()
        self.assertEqual({'autocare_off': 1}, self._results())

    def test_stale(self):
        self._poll(_action(age=30))
        self.compute.post.assert_not_called()
        self.assertEqual({'stale': 1}, self._results())

    def test_not_vertical(self):
        self.instance.flavor = _flavor(vcpus=2, vcpus_max=None)
        self._poll(_action())
        self.compute.post.assert_not_called()
        self.assertEqual({'not_vertical': 1}, self._results())

    def test_out_of_sync(self):
        self.instance.vcpus = 4
        self._poll(_action(frm=2, target=3))
        self.compute.post.assert_not_called()
        self.assertEqual({'out_of_sync': 1}, self._results())

    def test_invalid_target(self):
        self._poll(_action(target=9))
        self.compute.post.assert_not_called()
        self.assertEqual({'invalid': 1}, self._results())

    def test_locked(self):
        self.instance.locked = True
        self._poll(_action())
        self.compute.post.assert_not_called()
        self.assertEqual({'busy': 1}, self._results())

    def test_refused_no_capacity(self):
        self.compute.post.return_value = _resp(409, {'conflictingRequest': {
            'message': 'Unable to change the VCPU allocation: Placement '
                       'refused the allocation'}})
        self._poll(_action())
        self.assertEqual({'refused': 1}, self._results())

    def test_busy_task_state(self):
        self.compute.post.return_value = _resp(409, {'conflictingRequest': {
            'message': "Cannot 'setVcpus' instance while it is in "
                       "task_state setting_vcpus"}})
        self._poll(_action())
        self.assertEqual({'busy': 1}, self._results())

    def test_api_error(self):
        self.compute.post.return_value = _resp(500, {'computeFault': {
            'message': 'boom'}})
        self._poll(_action())
        self.assertEqual({'error': 1}, self._results())

    def test_unknown_vm_ignored(self):
        self.mock_fetch.return_value = _doc([_vm('libvirt-only', None)])
        self.manager.poll()
        self.mock_fetch.return_value = _doc([_vm('libvirt-only', _action())])
        self.manager.poll()
        self.compute.post.assert_not_called()
        self.assertEqual({}, self._results())

    def test_sleepcycle_down(self):
        self.mock_fetch.side_effect = OSError('connection refused')
        self.manager.poll()
        self.manager.poll()
        self.assertEqual(0, self.manager.metrics.sleepcycle_up)
        self.assertEqual(2, self.manager.metrics.poll_errors_total)

    def test_unknown_api_version(self):
        self.mock_fetch.return_value = _doc([_vm(self.name, _action())],
                                            version=5)
        self.manager.poll()
        self.compute.post.assert_not_called()
        self.assertEqual(0, self.manager.metrics.sleepcycle_up)

    def test_metrics_render(self):
        self._poll(_action())
        text = self.manager.metrics.render()
        self.assertIn('nova_autocare_sleepcycle_up 1', text)
        self.assertIn('nova_autocare_instance_enabled{vm_name="%s",vm_uuid='
                      '"%s"} 1' % (self.name, uuids.instance), text)
        self.assertIn('nova_autocare_actions_total{vm_name="%s",vm_uuid="%s",'
                      'decision="UP",result="applied"} 1'
                      % (self.name, uuids.instance), text)
        self.assertIn('nova_autocare_instance_info{vm_name="%s",vm_uuid="%s",'
                      'server_name="%s",project_id="%s",flavor="v"} 1'
                      % (self.name, uuids.instance,
                         self.instance.display_name or "",
                         self.instance.project_id), text)
        self.assertIn('nova_autocare_instance_vcpus{vm_name="%s",vm_uuid="%s",'
                      'state="max"} 8' % (self.name, uuids.instance), text)
        self.assertIn('nova_autocare_instance_vcpus{vm_name="%s",vm_uuid="%s",'
                      'state="current"} 2' % (self.name, uuids.instance),
                      text)

    def test_start_disabled(self):
        self.flags(enabled=False, group='autocare')
        with mock.patch('threading.Thread') as mock_thread:
            self.manager.start()
        mock_thread.assert_not_called()

    def test_start_enabled(self):
        self.flags(metrics_listen='', group='autocare')
        with mock.patch('threading.Thread') as mock_thread:
            self.manager.start()
        mock_thread.assert_called_once_with(
            target=self.manager._loop, name='autocare', daemon=True)
        mock_thread.return_value.start.assert_called_once_with()

    def test_metrics_server(self):
        self.flags(metrics_listen='127.0.0.1:0', group='autocare')
        with mock.patch.object(self.manager, '_loop'):
            self.manager.start()
        try:
            port = self.manager._httpd.server_address[1]
            import urllib.request
            with urllib.request.urlopen(
                    'http://127.0.0.1:%d/metrics' % port, timeout=5) as r:
                self.assertIn(b'nova_autocare_polls_total', r.read())
        finally:
            self.manager.stop()


class ComputeManagerAutocareTestCase(test.NoDBTestCase):

    def test_post_start_hook_starts_autocare(self):
        from nova.compute import manager as compute_manager
        self.flags(compute_driver='fake.SmallFakeDriver')
        compute = compute_manager.ComputeManager()
        with mock.patch.object(compute.autocare, 'start') as mock_start:
            compute.post_start_hook()
        mock_start.assert_called_once_with()
