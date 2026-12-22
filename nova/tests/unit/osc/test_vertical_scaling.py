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

"""Unit tests for the vertical scaling OpenStackClient commands."""

from unittest import mock

from oslo_serialization import jsonutils
from oslo_utils import importutils

from nova import test

osc_exceptions = importutils.try_import('osc_lib.exceptions')
if osc_exceptions is not None:
    from nova.osc import plugin
    from nova.osc.v1 import common
    from nova.osc.v1 import flavor as flavor_cmd
    from nova.osc.v1 import server as server_cmd

SERVER_ID = 'a2b8f5a4-11c3-4c05-9bd8-3b55c8c5c7a1'


def _resp(status=200, body=None, headers=None):
    resp = mock.Mock(status_code=status, headers=headers or {})
    resp.json.return_value = body or {}
    resp.text = jsonutils.dumps(body or {})
    return resp


def _server(**kw):
    server = {'id': SERVER_ID, 'name': 'vm1', 'status': 'ACTIVE',
              'OS-EXT-STS:task_state': None, 'vcpus_current': 2,
              'vcpus_min': 2, 'vcpus_max': 8}
    server.update(kw)
    return server


class _CommandTestCase(test.NoDBTestCase):

    def setUp(self):
        super().setUp()
        if osc_exceptions is None:
            self.skipTest('osc-lib is not installed')
        self.compute = mock.Mock()
        self.compute.find_server.return_value = mock.Mock(id=SERVER_ID)
        self.app = mock.Mock()
        self.app.client_manager.vertical_scaling = self.compute

    def _run(self, cls, argv):
        cmd = cls(self.app, None)
        args = cmd.get_parser('openstack').parse_args(argv)
        return cmd.take_action(args)


class PluginTestCase(_CommandTestCase):

    def test_make_client_uses_sdk_compute_proxy(self):
        instance = mock.Mock()
        self.assertIs(instance.sdk_connection.compute,
                      plugin.make_client(instance))

    def test_option(self):
        parser = mock.Mock()
        plugin.build_option_parser(parser)
        parser.add_argument.assert_called_once()


class CommonTestCase(_CommandTestCase):

    def test_request_uses_microversion(self):
        self.compute.get.return_value = _resp(200, {'x': 1})
        common.request(self.compute, 'get', '/servers/x')
        self.compute.get.assert_called_once_with('/servers/x',
                                                 microversion='2.105')

    def test_request_error_shows_nova_message(self):
        self.compute.post.return_value = _resp(
            409, {'conflictingRequest': {'message': 'no VCPU capacity'}})
        ex = self.assertRaises(osc_exceptions.CommandError, common.request,
                               self.compute, 'post', '/x')
        self.assertEqual('HTTP 409: no VCPU capacity', str(ex))

    def test_find_server_falls_back_to_all_projects(self):
        self.compute.find_server.side_effect = [None, mock.Mock(id='abc')]
        self.assertEqual('abc', common.find_server(self.compute, 'vm'))
        self.compute.find_server.assert_called_with(
            'vm', ignore_missing=True, all_projects=True)

    def test_find_server_missing(self):
        self.compute.find_server.return_value = None
        self.assertRaises(osc_exceptions.CommandError, common.find_server,
                          self.compute, 'vm')

    def test_get_server_old_api(self):
        self.compute.get.return_value = _resp(200, {'server': {'id': 'x'}})
        self.assertRaises(osc_exceptions.CommandError, common.get_server,
                          self.compute, 'x')

    def test_vcpus_max(self):
        self.assertEqual(8, common.vcpus_max(
            {'vcpus': 2, 'extra_specs': {'hw:vcpus_max': '8'}}))
        self.assertIsNone(common.vcpus_max(
            {'vcpus': 2, 'extra_specs': {'hw:vcpus_max': '2'}}))
        self.assertIsNone(common.vcpus_max({'vcpus': 2, 'extra_specs': {}}))


class ServerVcpusTestCase(_CommandTestCase):

    def test_show(self):
        self.compute.get.return_value = _resp(200, {'server': _server()})
        columns, values = self._run(server_cmd.ShowServerVcpus, ['vm1'])
        data = dict(zip(columns, values))
        self.assertEqual((2, 2, 8, True),
                         (data['vcpus_current'], data['vcpus_min'],
                          data['vcpus_max'], data['vertical']))

    def test_set(self):
        self.compute.get.return_value = _resp(200, {'server': _server()})
        self.compute.post.return_value = _resp(202)
        self._run(server_cmd.SetServerVcpus, ['vm1', '4'])
        self.compute.post.assert_called_once_with(
            '/servers/%s/action' % SERVER_ID,
            json={'setVcpus': {'vcpus': 4}}, microversion='2.105')

    def test_set_refused(self):
        self.compute.get.return_value = _resp(200, {'server': _server()})
        self.compute.post.return_value = _resp(
            400, {'badRequest': {'message': 'outside the allowed range'}})
        self.assertRaises(osc_exceptions.CommandError, self._run,
                          server_cmd.SetServerVcpus, ['vm1', '20'])

    @mock.patch('time.sleep')
    def test_set_wait(self, mock_sleep):
        self.compute.get.side_effect = [
            _resp(200, {'server': _server()}),
            _resp(200, {'server': _server(**{
                'OS-EXT-STS:task_state': 'setting_vcpus'})}),
            _resp(200, {'server': _server(vcpus_current=4)})]
        self.compute.post.return_value = _resp(
            202, headers={'x-openstack-request-id': 'req-1'})
        self._run(server_cmd.SetServerVcpus, ['vm1', '4', '--wait'])
        self.assertEqual(3, self.compute.get.call_count)

    @mock.patch('time.sleep')
    def test_set_wait_failed(self, mock_sleep):
        self.compute.get.side_effect = [
            _resp(200, {'server': _server()}),
            _resp(200, {'server': _server()})]
        self.compute.post.return_value = _resp(
            202, headers={'x-openstack-request-id': 'req-1'})
        ex = self.assertRaises(osc_exceptions.CommandError, self._run,
                               server_cmd.SetServerVcpus,
                               ['vm1', '4', '--wait'])
        self.assertIn('req-1', str(ex))

    def test_list(self):
        self.compute.get.return_value = _resp(200, {'servers': [
            _server(), _server(id='s2', name='static', vcpus_current=1,
                               vcpus_min=1, vcpus_max=None)]})
        headers, rows = self._run(server_cmd.ListServerVcpus,
                                  ['--all-projects', '--vertical'])
        rows = list(rows)
        self.assertEqual(['ID', 'Name', 'vCPUs', 'Min', 'Max', 'Autocare'],
                         headers)
        self.assertEqual([(SERVER_ID, 'vm1', 2, 2, 8, False)], rows)
        url = self.compute.get.call_args[0][0]
        self.assertIn('all_tenants=1', url)

    def test_list_paginates(self):
        self.compute.get.side_effect = [
            _resp(200, {'servers': [_server()], 'servers_links': [{}]}),
            _resp(200, {'servers': []})]
        headers, rows = self._run(server_cmd.ListServerVcpus, ['--long'])
        self.assertEqual(1, len(list(rows)))
        self.assertIn('marker=%s' % SERVER_ID,
                      self.compute.get.call_args[0][0])


class VerticalFlavorTestCase(_CommandTestCase):

    FLAVOR = {'id': 'f1', 'name': 'm1.vertical', 'vcpus': 2, 'ram': 2048,
              'disk': 10, 'OS-FLV-EXT-DATA:ephemeral': 0, 'swap': 0,
              'os-flavor-access:is_public': True,
              'extra_specs': {'hw:vcpus_max': '8'}}

    def setUp(self):
        super().setUp()
        self.compute.find_flavor.return_value = mock.Mock(id='f1')
        self.compute.get.return_value = _resp(200, {'flavor': self.FLAVOR})

    def test_create(self):
        self.compute.post.side_effect = [
            _resp(200, {'flavor': self.FLAVOR}), _resp(200)]
        columns, values = self._run(flavor_cmd.CreateVerticalFlavor, [
            'm1.vertical', '--vcpus-min', '2', '--vcpus-max', '8',
            '--ram', '2048', '--disk', '10', '--placement', 'max'])
        body = self.compute.post.call_args_list[0][1]['json']['flavor']
        self.assertEqual(2, body['vcpus'])
        self.assertEqual(
            mock.call('/flavors/f1/os-extra_specs',
                      json={'extra_specs': {'hw:vcpus_max': '8',
                                            'hw:vcpus_placement': 'max'}},
                      microversion='2.105'),
            self.compute.post.call_args_list[1])
        self.assertEqual(8, dict(zip(columns, values))['vcpus_max'])

    def test_create_rolls_back(self):
        self.compute.post.side_effect = [
            _resp(200, {'flavor': self.FLAVOR}),
            _resp(400, {'badRequest': {'message': 'invalid'}})]
        self.compute.delete.return_value = _resp(202)
        self.assertRaises(osc_exceptions.CommandError, self._run,
                          flavor_cmd.CreateVerticalFlavor, [
                              'm1.vertical', '--vcpus-min', '2',
                              '--vcpus-max', '8', '--ram', '2048'])
        self.compute.delete.assert_called_once_with('/flavors/f1',
                                                    microversion='2.105')

    def test_create_max_must_be_greater(self):
        self.assertRaises(osc_exceptions.CommandError, self._run,
                          flavor_cmd.CreateVerticalFlavor, [
                              'f', '--vcpus-min', '4', '--vcpus-max', '4',
                              '--ram', '512'])
        self.compute.post.assert_not_called()

    def test_list(self):
        static = dict(self.FLAVOR, id='f2', name='static', extra_specs={})
        self.compute.get.return_value = _resp(
            200, {'flavors': [static, self.FLAVOR]})
        headers, rows = self._run(flavor_cmd.ListVerticalFlavor, [])
        self.assertEqual([('f1', 'm1.vertical', 2, 8, 'default', 2048)],
                         list(rows))

    def test_show(self):
        columns, values = self._run(flavor_cmd.ShowVerticalFlavor,
                                    ['m1.vertical'])
        self.assertEqual(8, dict(zip(columns, values))['vcpus_max'])

    def test_set(self):
        self.compute.post.return_value = _resp(200)
        self.compute.delete.return_value = _resp(200)
        flavor = dict(self.FLAVOR, extra_specs={'hw:vcpus_max': '8',
                                                'hw:vcpus_placement': 'max'})
        self.compute.get.return_value = _resp(200, {'flavor': flavor})
        self._run(flavor_cmd.SetVerticalFlavor,
                  ['f1', '--vcpus-max', '12', '--default-placement'])
        self.compute.post.assert_called_once_with(
            '/flavors/f1/os-extra_specs',
            json={'extra_specs': {'hw:vcpus_max': '12'}},
            microversion='2.105')
        self.compute.delete.assert_called_once_with(
            '/flavors/f1/os-extra_specs/hw:vcpus_placement',
            microversion='2.105')

    def test_set_nothing(self):
        self.assertRaises(osc_exceptions.CommandError, self._run,
                          flavor_cmd.SetVerticalFlavor, ['f1'])
