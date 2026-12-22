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

"""Autocare: apply sleepcycle's vCPU decisions to this host's instances.

sleepcycle (``sleepcycle scale --listen``) runs on the compute node,
measures every VM from the host with eBPF and decides, every second, UP,
DOWN or HOLD for each one; it keeps each VM's last UP/DOWN at
``GET /actions`` until the next one. It is a separate program and is not
modified: this module is only the glue on the nova-compute side.

The :class:`AutocareManager` polls ``/actions`` and, for each new action
of an instance of this host with Autocare on (instance metadata
``autocare=true``) and a vertical flavor, calls ``setVcpus`` on the
compute REST API (microversion 2.105) with the ``[autocare]`` keystone
credentials. The change then follows the normal path: policy, the
project's cores quota, the claim in Placement, the ``set_vcpus``
instance action and notifications. Refusals (no capacity, quota, task in
progress) are logged and counted; sleepcycle decides again later.

It also serves Prometheus metrics about what it applied at
``[autocare] metrics_listen``.
"""

import http.server
import threading
import time
import urllib.request

from keystoneauth1 import loading as ks_loading
from oslo_log import log as logging
from oslo_serialization import jsonutils
from oslo_utils import strutils

import nova.conf
from nova import context as nova_context
from nova import objects
from nova.virt import hardware

CONF = nova.conf.CONF
LOG = logging.getLogger(__name__)

SLEEPCYCLE_API_VERSION = 4
COMPUTE_MICROVERSION = '2.105'

# result label of nova_autocare_actions_total
APPLIED = 'applied'
REFUSED = 'refused'            # quota or no VCPU capacity in Placement (409)
BUSY = 'busy'                  # task in progress, not ACTIVE, locked
STALE = 'stale'                # older than [autocare] max_action_age
DISABLED = 'autocare_off'      # instance without Autocare
NOT_VERTICAL = 'not_vertical'  # flavor without hw:vcpus_max
OUT_OF_SYNC = 'out_of_sync'    # sleepcycle's "from" != nova's vCPUs
INVALID = 'invalid'            # unknown action or target out of range
ERROR = 'error'
RESULTS = (APPLIED, REFUSED, BUSY, STALE, DISABLED, NOT_VERTICAL,
           OUT_OF_SYNC, INVALID, ERROR)


def autocare_enabled(instance):
    """Whether Autocare is on for this instance (its metadata)."""
    metadata = instance.metadata or {}
    value = metadata.get(CONF.autocare.metadata_key)
    return strutils.bool_from_string(value, default=False)


class Metrics(object):
    """Autocare counters, rendered in the Prometheus text format."""

    def __init__(self):
        self._lock = threading.Lock()
        self.actions = {}        # (vm_name, vm_uuid, action, result) -> n
        self.last_applied = {}   # (vm_name, vm_uuid) -> unix seconds
        self.instances = {}      # (vm_name, vm_uuid) -> instance info
        self.sleepcycle_up = 0
        self.sleepcycle_run = 0
        self.polls_total = 0
        self.poll_errors_total = 0

    def count(self, name, uuid, action, result):
        with self._lock:
            key = (name, uuid, action, result)
            self.actions[key] = self.actions.get(key, 0) + 1
            if result == APPLIED:
                self.last_applied[(name, uuid)] = time.time()

    def set_instances(self, instances):
        with self._lock:
            self.instances = dict(instances)
            # Start every counter of the host's instances at 0: a series
            # born at 1 hides its first increase from increase()/rate().
            for name, uuid in self.instances:
                for action in ('UP', 'DOWN'):
                    for result in RESULTS:
                        self.actions.setdefault(
                            (name, uuid, action, result), 0)
            # forget the never-used series of instances gone from the host
            self.actions = {
                key: n for key, n in self.actions.items()
                if n or (key[0], key[1]) in self.instances}

    def polled(self, ok, run=None):
        with self._lock:
            self.polls_total += 1
            self.sleepcycle_up = 1 if ok else 0
            if not ok:
                self.poll_errors_total += 1
            if run:
                self.sleepcycle_run = run

    @staticmethod
    def _labels(**labels):
        def esc(value):
            return (str(value).replace('\\', '\\\\').replace('"', '\\"')
                    .replace('\n', '\\n'))
        return '{%s}' % ','.join('%s="%s"' % (k, esc(v))
                                 for k, v in labels.items())

    def render(self):
        with self._lock:
            lines = [
                '# HELP nova_autocare_sleepcycle_up 1 if the last read of '
                'sleepcycle /actions worked.',
                '# TYPE nova_autocare_sleepcycle_up gauge',
                'nova_autocare_sleepcycle_up %d' % self.sleepcycle_up,
                '# HELP nova_autocare_sleepcycle_run_start_seconds When the '
                'running sleepcycle scale started (Unix time).',
                '# TYPE nova_autocare_sleepcycle_run_start_seconds gauge',
                'nova_autocare_sleepcycle_run_start_seconds %.3f'
                % (self.sleepcycle_run / 1000.0),
                '# HELP nova_autocare_polls_total Reads of sleepcycle '
                '/actions.',
                '# TYPE nova_autocare_polls_total counter',
                'nova_autocare_polls_total %d' % self.polls_total,
                '# HELP nova_autocare_poll_errors_total Failed reads of '
                'sleepcycle /actions.',
                '# TYPE nova_autocare_poll_errors_total counter',
                'nova_autocare_poll_errors_total %d' % self.poll_errors_total,
                '# HELP nova_autocare_instance_enabled Instances of this '
                'host: 1 with Autocare on, 0 off.',
                '# TYPE nova_autocare_instance_enabled gauge',
            ]
            for (name, uuid), info in sorted(self.instances.items()):
                lines.append('nova_autocare_instance_enabled%s %d' % (
                    self._labels(vm_name=name, vm_uuid=uuid),
                    info['autocare']))
            lines += [
                '# HELP nova_autocare_instance_info Instances of this host '
                '(value 1), with their nova name, project and flavor.',
                '# TYPE nova_autocare_instance_info gauge',
            ]
            for (name, uuid), info in sorted(self.instances.items()):
                lines.append('nova_autocare_instance_info%s 1' % self._labels(
                    vm_name=name, vm_uuid=uuid,
                    server_name=info['server_name'],
                    project_id=info['project_id'], flavor=info['flavor']))
            lines += [
                '# HELP nova_autocare_instance_vcpus vCPUs of the instances '
                'as nova sees them: current (instance.vcpus), min (flavor '
                'vcpus) and max (hw:vcpus_max, vertical flavors only).',
                '# TYPE nova_autocare_instance_vcpus gauge',
            ]
            for (name, uuid), info in sorted(self.instances.items()):
                for state in ('current', 'min', 'max'):
                    if info.get(state) is not None:
                        lines.append('nova_autocare_instance_vcpus%s %d' % (
                            self._labels(vm_name=name, vm_uuid=uuid,
                                         state=state), info[state]))
            lines += [
                '# HELP nova_autocare_actions_total sleepcycle UP/DOWN '
                'decisions handled by nova-compute, by result.',
                '# TYPE nova_autocare_actions_total counter',
            ]
            for (name, uuid, action, result), n in sorted(
                    self.actions.items()):
                lines.append('nova_autocare_actions_total%s %d' % (
                    self._labels(vm_name=name, vm_uuid=uuid,
                                 decision=action, result=result), n))
            lines += [
                '# HELP nova_autocare_last_applied_timestamp_seconds When '
                'the last decision was applied to the VM.',
                '# TYPE nova_autocare_last_applied_timestamp_seconds gauge',
            ]
            for (name, uuid), when in sorted(self.last_applied.items()):
                lines.append(
                    'nova_autocare_last_applied_timestamp_seconds%s %.3f' % (
                        self._labels(vm_name=name, vm_uuid=uuid), when))
        return '\n'.join(lines) + '\n'


class _MetricsHandler(http.server.BaseHTTPRequestHandler):
    metrics = None

    def do_GET(self):
        if self.path.split('?')[0].rstrip('/') != '/metrics':
            self.send_error(404)
            return
        body = self.metrics.render().encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain; version=0.0.4')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # no access log in nova's log
        pass


class AutocareManager(object):
    """Applies sleepcycle's decisions to this host's Autocare instances."""

    def __init__(self, host, compute_client=None):
        self.host = host
        self.metrics = Metrics()
        self._compute = compute_client
        self._stop = threading.Event()
        self._thread = None
        self._httpd = None
        self._run = None            # sleepcycle run (start time, ms)
        self._seen = {}             # vm name -> last action id handled
        self._instances = {}        # vm name -> (uuid, autocare on)
        self._instances_at = 0.0
        self._unreachable = False

    # life cycle

    def start(self):
        if not CONF.autocare.enabled:
            return
        LOG.info('Autocare: applying sleepcycle decisions from %s/actions '
                 'to the instances with %s=true',
                 CONF.autocare.sleepcycle_url.rstrip('/'),
                 CONF.autocare.metadata_key)
        self._stop.clear()
        if CONF.autocare.metrics_listen:
            self._start_metrics_server(CONF.autocare.metrics_listen)
        self._thread = threading.Thread(
            target=self._loop, name='autocare', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    def _start_metrics_server(self, listen):
        host, _, port = listen.rpartition(':')
        handler = type('Handler', (_MetricsHandler,),
                       {'metrics': self.metrics})
        try:
            self._httpd = http.server.ThreadingHTTPServer(
                (host.strip('[]') or '127.0.0.1', int(port)), handler)
        except (OSError, ValueError) as e:
            LOG.error('Autocare: cannot serve metrics at %s: %s', listen, e)
            return
        threading.Thread(target=self._httpd.serve_forever,
                         name='autocare-metrics', daemon=True).start()
        LOG.info('Autocare: metrics at http://%s/metrics', listen)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:
                LOG.exception('Autocare: unexpected error')
            self._stop.wait(CONF.autocare.poll_interval)

    # one poll

    def _fetch_actions(self):
        url = CONF.autocare.sleepcycle_url.rstrip('/') + '/actions'
        with urllib.request.urlopen(
                url, timeout=CONF.autocare.http_timeout) as resp:
            return jsonutils.loads(resp.read())

    def poll(self):
        try:
            doc = self._fetch_actions()
        except Exception as e:
            self.metrics.polled(False)
            if not self._unreachable:
                LOG.warning('Autocare: sleepcycle is not answering at %s '
                            '(%s); retrying every %s s',
                            CONF.autocare.sleepcycle_url, e,
                            CONF.autocare.poll_interval)
                self._unreachable = True
            return
        if doc.get('version') != SLEEPCYCLE_API_VERSION:
            self.metrics.polled(False)
            if not self._unreachable:
                LOG.error('Autocare: sleepcycle /actions version %s, this '
                          'nova reads version %d', doc.get('version'),
                          SLEEPCYCLE_API_VERSION)
                self._unreachable = True
            return
        if self._unreachable:
            LOG.info('Autocare: sleepcycle is answering again')
            self._unreachable = False
        self.metrics.polled(True, doc.get('run'))

        ctxt = nova_context.get_admin_context()
        first = self._run != doc.get('run')
        if first:
            # a new sleepcycle run numbers its actions from 1 again; the
            # actions already there were taken before we were watching
            self._run = doc.get('run')
            self._seen = {}
        if first or (time.monotonic() - self._instances_at >=
                     CONF.autocare.instance_refresh_interval):
            self._refresh_instances(ctxt)

        for vm in doc.get('vms') or []:
            action = vm.get('last_action')
            if not action:
                continue
            name = vm.get('name')
            if action.get('id', 0) <= self._seen.get(name, 0):
                continue
            self._seen[name] = action.get('id', 0)
            if first:
                continue
            try:
                self._handle(ctxt, name, action)
            except Exception:
                LOG.exception('Autocare: failed to handle %s %s of %s',
                              action.get('action'), action.get('id'), name)
                self.metrics.count(name, '', action.get('action'), ERROR)

    def _refresh_instances(self, ctxt):
        instances = objects.InstanceList.get_by_host(
            ctxt, self.host,
            expected_attrs=['metadata', 'flavor', 'system_metadata'])
        self._instances = {inst.name: (inst.uuid, autocare_enabled(inst))
                           for inst in instances}
        self._instances_at = time.monotonic()
        self.metrics.set_instances(
            {(inst.name, inst.uuid): self._instance_info(inst)
             for inst in instances})

    @staticmethod
    def _instance_info(instance):
        info = {'server_name': instance.display_name or '',
                'project_id': instance.project_id or '',
                'flavor': '', 'autocare': int(autocare_enabled(instance)),
                'current': None, 'min': None, 'max': None}
        try:
            flavor = instance.flavor
            info['flavor'] = flavor.name
            info['min'] = flavor.vcpus
            info['max'] = hardware.get_vcpus_max(flavor,
                                                 instance.image_meta)
            info['current'] = hardware.get_vcpus_current(instance, flavor)
        except Exception:
            LOG.debug('Autocare: no flavor details for %s', instance.uuid,
                      exc_info=True)
        return info

    # one action

    def _handle(self, ctxt, name, action):
        if name not in self._instances:
            # maybe created since the last refresh
            self._refresh_instances(ctxt)
        if name not in self._instances:
            LOG.debug('Autocare: %s is not a nova instance of this host',
                      name)
            return
        uuid = self._instances[name][0]
        kind = action.get('action')

        def count(result):
            self.metrics.count(name, uuid, kind, result)

        instance = objects.Instance.get_by_uuid(
            ctxt, uuid, expected_attrs=['metadata', 'flavor',
                                        'system_metadata'])
        if not autocare_enabled(instance):
            LOG.debug('Autocare: %s %s->%s decided by sleepcycle, but '
                      'Autocare is off', kind, action.get('from'),
                      action.get('target'), instance=instance)
            count(DISABLED)
            return

        age = time.time() - action.get('timestamp_ms', 0) / 1000.0
        if age > CONF.autocare.max_action_age:
            LOG.warning('Autocare: %s %s->%s is %.1f s old, not applied',
                        kind, action.get('from'), action.get('target'), age,
                        instance=instance)
            count(STALE)
            return

        vcpus_max = hardware.get_vcpus_max(instance.flavor,
                                           instance.image_meta)
        if not vcpus_max:
            LOG.info('Autocare is on but the flavor is not vertical '
                     '(hw:vcpus_max); %s not applied', kind,
                     instance=instance)
            count(NOT_VERTICAL)
            return
        target = action.get('target')
        if kind not in ('UP', 'DOWN') or not isinstance(target, int) or \
                not instance.flavor.vcpus <= target <= vcpus_max:
            LOG.warning('Autocare: invalid decision %s', action,
                        instance=instance)
            count(INVALID)
            return
        current = hardware.get_vcpus_current(instance)
        if current != action.get('from'):
            LOG.info('Autocare: %s %s->%s skipped, the instance has %d '
                     'vCPUs now', kind, action.get('from'), target, current,
                     instance=instance)
            count(OUT_OF_SYNC)
            return
        if instance.locked:
            LOG.info('Autocare: %s %d->%d skipped, the instance is locked',
                     kind, current, target, instance=instance)
            count(BUSY)
            return

        status, message = self._set_vcpus(uuid, target)
        if status == 202:
            LOG.info('Autocare: %s %d->%d [%s] applied, %.1f s after the '
                     'decision', kind, current, target, action.get('code'),
                     age, instance=instance)
            count(APPLIED)
        elif status == 409:
            # quota or no VCPU capacity on the host (REFUSED), or the
            # instance is busy: task in progress, not ACTIVE, locked
            busy = any(word in message
                       for word in ('task_state', 'vm_state', 'locked'))
            LOG.warning('Autocare: %s %d->%d refused: %s', kind, current,
                        target, message, instance=instance)
            count(BUSY if busy else REFUSED)
        else:
            LOG.error('Autocare: %s %d->%d failed: HTTP %s %s', kind,
                      current, target, status, message, instance=instance)
            count(ERROR)

    # compute API

    def _client(self):
        if self._compute is None:
            auth = ks_loading.load_auth_from_conf_options(CONF, 'autocare')
            session = ks_loading.load_session_from_conf_options(
                CONF, 'autocare', auth=auth)
            self._compute = ks_loading.load_adapter_from_conf_options(
                CONF, 'autocare', session=session, auth=auth,
                raise_exc=False)
        return self._compute

    def _set_vcpus(self, uuid, vcpus):
        resp = self._client().post(
            '/servers/%s/action' % uuid,
            json={'setVcpus': {'vcpus': vcpus}},
            microversion=COMPUTE_MICROVERSION)
        message = ''
        if resp.status_code >= 400:
            message = resp.text
            try:
                body = jsonutils.loads(resp.text)
                message = next(iter(body.values()))['message']
            except Exception:
                pass
        return resp.status_code, message
