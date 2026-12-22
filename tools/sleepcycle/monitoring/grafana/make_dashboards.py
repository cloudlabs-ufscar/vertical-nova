#!/usr/bin/env python3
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

"""Generate the Grafana dashboards of sleepcycle + nova Autocare.

    python3 make_dashboards.py      # writes dashboards/*.json

- sleepcycle-vms.json  "VMs - uso de vCPUs": every VM of the node
- sleepcycle-vm.json   "VM - detalhes": one VM in detail
- nova-autocare.json   "nova Autocare": what nova-compute applied

Metrics: sleepcycle scale (sleepcycle_scale_*), sleepcycle export
(sleepcycle_vcpu_*) and nova-compute Autocare (nova_autocare_*). VMs are
shown by their nova name (nova_autocare_instance_info), or by the libvirt
domain name when they are not nova instances.
"""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'dashboards')

DS = {'type': 'prometheus', 'uid': '${ds}'}
NODE = 'instance=~"$node"'

LINKS = [{'type': 'dashboards', 'tags': ['sleepcycle'], 'asDropdown': True,
          'includeVars': True, 'keepTime': True, 'title': 'Dashboards'}]


def named(expr):
    """Add a server_name label: the nova name, else the libvirt name."""
    return ('(%(e)s) * on(instance, vm_name) group_left(server_name) '
            'max by (instance, vm_name, server_name) '
            '(nova_autocare_instance_info{%(n)s}) '
            'or on(instance, vm_name) '
            'label_replace(%(e)s, "server_name", "$1", "vm_name", "(.+)")'
            % {'e': expr, 'n': NODE})


def busy(window, vmsel):
    """vCPUs in use: load mean of the window x plugged vCPUs."""
    return ('sum by (instance, vm_name) (sleepcycle_scale_share_ratio{%(s)s,'
            'kind="load",window="%(w)s",stat="mean"}) * on(instance, vm_name)'
            ' sum by (instance, vm_name) (sleepcycle_scale_vcpus{%(s)s,'
            'state="online"})' % {'s': vmsel, 'w': window})


class Ids(object):
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return self.n


def target(expr, legend='', ref='A', **kw):
    t = {'refId': ref, 'expr': expr, 'legendFormat': legend,
         'datasource': DS, 'range': True}
    t.update(kw)
    return t


def targets(*items):
    return [target(e, l, chr(65 + i)) for i, (e, l) in enumerate(items)]


def timeseries(pid, title, tgts, x, y, w=12, h=8, unit=None, mn=None,
               mx=None, stack=False, step=False, fill=10, overrides=None,
               description='', legend_calcs=('lastNotNull', 'mean', 'max')):
    custom = {'drawStyle': 'line', 'lineWidth': 2, 'fillOpacity': fill,
              'showPoints': 'never', 'spanNulls': True,
              'lineInterpolation': 'stepAfter' if step else 'linear',
              'stacking': {'mode': 'normal' if stack else 'none'}}
    defaults = {'custom': custom}
    if unit:
        defaults['unit'] = unit
    if mn is not None:
        defaults['min'] = mn
    if mx is not None:
        defaults['max'] = mx
    return {'id': pid, 'type': 'timeseries', 'title': title,
            'description': description, 'datasource': DS,
            'gridPos': {'x': x, 'y': y, 'w': w, 'h': h}, 'targets': tgts,
            'fieldConfig': {'defaults': defaults,
                            'overrides': overrides or []},
            'options': {'legend': {'displayMode': 'table',
                                   'placement': 'bottom',
                                   'calcs': list(legend_calcs)},
                        'tooltip': {'mode': 'multi', 'sort': 'desc'}}}


def stat(pid, title, tgts, x, y, w=4, h=4, unit=None, mappings=None,
         thresholds=None, text_mode='auto', decimals=None, color='value',
         description=''):
    defaults = {'mappings': mappings or []}
    if unit:
        defaults['unit'] = unit
    if decimals is not None:
        defaults['decimals'] = decimals
    defaults['thresholds'] = thresholds or {
        'mode': 'absolute', 'steps': [{'color': 'blue', 'value': None}]}
    return {'id': pid, 'type': 'stat', 'title': title,
            'description': description, 'datasource': DS,
            'gridPos': {'x': x, 'y': y, 'w': w, 'h': h}, 'targets': tgts,
            'fieldConfig': {'defaults': defaults, 'overrides': []},
            'options': {'reduceOptions': {'calcs': ['lastNotNull'],
                                          'fields': '', 'values': False},
                        'colorMode': color, 'graphMode': 'none',
                        'textMode': text_mode, 'justifyMode': 'center'}}


def row(pid, title, y):
    return {'id': pid, 'type': 'row', 'title': title, 'collapsed': False,
            'gridPos': {'x': 0, 'y': y, 'w': 24, 'h': 1}, 'panels': []}


def load_thresholds():
    return {'mode': 'absolute', 'steps': [
        {'color': 'blue', 'value': None}, {'color': 'green', 'value': 0.4},
        {'color': 'red', 'value': 0.8}]}


def dashed(name, color):
    return {'matcher': {'id': 'byName', 'options': name}, 'properties': [
        {'id': 'custom.lineStyle', 'value': {'fill': 'dash',
                                              'dash': [10, 10]}},
        {'id': 'custom.fillOpacity', 'value': 0},
        {'id': 'color', 'value': {'mode': 'fixed', 'fixedColor': color}}]}


def color(name, value, fill=None):
    props = [{'id': 'color', 'value': {'mode': 'fixed',
                                       'fixedColor': value}}]
    if fill is not None:
        props.append({'id': 'custom.fillOpacity', 'value': fill})
    return {'matcher': {'id': 'byName', 'options': name},
            'properties': props}


def band(upper, lower, value='#73BF69'):
    """Fill between the p95 and p5 series."""
    return [
        {'matcher': {'id': 'byName', 'options': upper}, 'properties': [
            {'id': 'custom.fillBelowTo', 'value': lower},
            {'id': 'custom.fillOpacity', 'value': 20},
            {'id': 'custom.lineWidth', 'value': 1},
            {'id': 'color', 'value': {'mode': 'fixed',
                                      'fixedColor': value}}]},
        {'matcher': {'id': 'byName', 'options': lower}, 'properties': [
            {'id': 'custom.lineWidth', 'value': 1},
            {'id': 'custom.fillOpacity', 'value': 0},
            {'id': 'color', 'value': {'mode': 'fixed',
                                      'fixedColor': value}}]},
    ]


def thresholds_targets(start_ref):
    return [
        target('max(sleepcycle_scale_policy_threshold_ratio{%s,'
               'threshold="upper"})' % NODE, 'T_up (sobe)',
               chr(start_ref)),
        target('max(sleepcycle_scale_policy_threshold_ratio{%s,'
               'threshold="lower"})' % NODE, 'T_down (desce)',
               chr(start_ref + 1)),
    ]


def var_ds():
    return {'name': 'ds', 'type': 'datasource', 'query': 'prometheus',
            'label': 'Fonte de dados', 'current': {}, 'hide': 0}


def var_node():
    return {'name': 'node', 'type': 'query', 'datasource': DS,
            'label': 'Nó de compute',
            'query': {'query': 'label_values(sleepcycle_scale_vms, instance)',
                      'refId': 'node'},
            'definition': 'label_values(sleepcycle_scale_vms, instance)',
            'includeAll': True, 'multi': True, 'refresh': 2, 'sort': 1,
            'current': {'selected': True, 'text': ['All'],
                        'value': ['$__all']}}


def var_vm(multi):
    # value: libvirt name (the label of every series); text: nova name
    query = ('query_result(max by (vm_name, server_name) '
             '(nova_autocare_instance_info{%(n)s}) or on(vm_name) '
             'label_replace(max by (vm_name) (sleepcycle_scale_vcpus{%(n)s}),'
             ' "server_name", "$1", "vm_name", "(.+)"))' % {'n': NODE})
    v = {'name': 'vm', 'type': 'query', 'datasource': DS, 'label': 'VM',
         'query': {'query': query, 'refId': 'vm'}, 'definition': query,
         'regex': '/server_name="(?<text>[^"]*)",\\s*'
                  'vm_name="(?<value>[^"]*)"/',
         'refresh': 2, 'sort': 1, 'multi': multi, 'includeAll': multi}
    if multi:
        v['current'] = {'selected': True, 'text': ['All'],
                        'value': ['$__all']}
    return v


def dashboard(uid, title, panels, variables, description, annotations=()):
    return {
        'uid': uid, 'title': title, 'description': description,
        'schemaVersion': 39, 'version': 1, 'editable': True,
        'time': {'from': 'now-1h', 'to': 'now'}, 'refresh': '10s',
        'tags': ['sleepcycle', 'nova', 'autocare'], 'links': LINKS,
        'templating': {'list': variables},
        'annotations': {'list': [
            {'builtIn': 1, 'datasource': {'type': 'grafana',
                                          'uid': '-- Grafana --'},
             'enable': True, 'hide': True, 'iconColor': 'rgba(0,211,255,1)',
             'name': 'Annotations & Alerts', 'type': 'dashboard'}] +
            list(annotations)},
        'panels': panels,
    }


# -------------------------------------------------------------- all VMs ---

def vms_dashboard():
    i = Ids()
    vm = '%s,vm_name=~"$vm"' % NODE
    p = []
    y = 0
    p.append(stat(i(), 'VMs no nó', targets(
        ('sum(sleepcycle_scale_vms{%s})' % NODE, '')), 0, y))
    p.append(stat(i(), 'vCPUs plugadas (total)', targets(
        ('sum(sleepcycle_scale_vcpus{%s,state="online"})' % vm, '')), 4, y))
    p.append(stat(i(), 'vCPUs em uso (total, agora)', targets(
        ('sum(%s)' % busy('now', vm), '')), 8, y, decimals=2,
        description='Soma, por VM, do uso médio da última janela (1 s) '
                    'vezes as vCPUs plugadas.'))
    p.append(stat(i(), 'Uso médio das VMs (agora)', targets(
        ('avg(sleepcycle_scale_share_ratio{%s,kind="load",window="now",'
         'stat="mean"})' % vm, '')), 12, y, unit='percentunit',
        thresholds=load_thresholds()))
    p.append(stat(i(), 'VMs com Autocare', targets(
        ('sum(nova_autocare_instance_enabled{%s}) or vector(0)' % NODE,
         '')), 16, y))
    p.append(stat(i(), 'UP / DOWN aplicados pelo Nova (período)', targets(
        ('sum(increase(nova_autocare_actions_total{%s,result="applied",'
         'decision="UP"}[$__range])) or vector(0)' % NODE, 'UP'),
        ('sum(increase(nova_autocare_actions_total{%s,result="applied",'
         'decision="DOWN"}[$__range])) or vector(0)' % NODE, 'DOWN')), 20, y,
        decimals=0, text_mode='value_and_name'))
    y += 4

    p.append(timeseries(i(), 'vCPUs plugadas por VM', targets(
        (named('sleepcycle_scale_vcpus{%s,state="online"}' % vm),
         '{{server_name}}')), 0, y, h=9, step=True, mn=0, fill=0,
        description='vCPUs online de cada VM (threads de vCPU vivas). '
                    'Degraus = hotplug (UP) ou unplug (DOWN).'))
    p.append(timeseries(i(), 'vCPUs em uso por VM (agora)', targets(
        (named(busy('now', vm)), '{{server_name}}')), 12, y, h=9, mn=0,
        fill=0, description='Uso médio da janela de 1 s (used + wait) '
                            'vezes as vCPUs plugadas: quantas vCPUs a VM '
                            'está de fato usando.'))
    y += 9

    p.append(timeseries(i(), 'Uso de CPU por VM: janela de 1 s (média)',
        targets((named('sleepcycle_scale_share_ratio{%s,kind="load",'
                       'window="now",stat="mean"}' % vm), '{{server_name}}')) +
        thresholds_targets(66), 0, y, h=9, unit='percentunit', mn=0,
        mx=1, fill=0,
        overrides=[dashed('T_up (sobe)', 'red'),
                   dashed('T_down (desce)', 'blue')],
        description='load = used + wait, por vCPU plugada. Acima de T_up '
                    'o sleepcycle pede UP; abaixo de T_down, DOWN.'))
    p.append(timeseries(i(), 'Uso de CPU por VM: janela longa (média)',
        targets((named('sleepcycle_scale_share_ratio{%s,kind="load",'
                       'window="long",stat="mean"}' % vm),
                 '{{server_name}}')) +
        thresholds_targets(66), 12, y, h=9, unit='percentunit', mn=0,
        mx=1, fill=0,
        overrides=[dashed('T_up (sobe)', 'red'),
                   dashed('T_down (desce)', 'blue')],
        description='Janela longa do sleepcycle (padrão 300 s, reiniciada '
                    'a cada mudança de vCPUs).'))
    y += 9

    gauge = {
        'id': i(), 'type': 'bargauge', 'title': 'Uso agora por VM',
        'datasource': DS, 'gridPos': {'x': 0, 'y': y, 'w': 12, 'h': 8},
        'targets': [target(named('sleepcycle_scale_share_ratio{%s,'
                                 'kind="load",window="now",stat="mean"}'
                                 % vm), '{{server_name}}', instant=True,
                           range=False)],
        'fieldConfig': {'defaults': {'unit': 'percentunit', 'min': 0,
                                     'max': 1,
                                     'thresholds': load_thresholds()},
                        'overrides': []},
        'options': {'orientation': 'horizontal', 'displayMode': 'lcd',
                    'showUnfilled': True, 'valueMode': 'color',
                    'reduceOptions': {'calcs': ['lastNotNull'],
                                      'values': False}}}
    p.append(gauge)
    vgauge = dict(gauge, id=i(), title='vCPUs plugadas / máximo por VM',
                  gridPos={'x': 12, 'y': y, 'w': 12, 'h': 8},
                  targets=[target(named(
                      'sum by (instance, vm_name) (sleepcycle_scale_vcpus{%s,'
                      'state="online"}) / on(instance, vm_name) sum by '
                      '(instance, vm_name) (sleepcycle_scale_vcpus{%s,'
                      'state="max"})' % (vm, vm)), '{{server_name}}',
                      instant=True, range=False)])
    vgauge['fieldConfig'] = {'defaults': {
        'unit': 'percentunit', 'min': 0, 'max': 1,
        'thresholds': {'mode': 'absolute', 'steps': [
            {'color': 'green', 'value': None},
            {'color': 'orange', 'value': 0.75},
            {'color': 'red', 'value': 1}]}}, 'overrides': []}
    vgauge['description'] = ('Fração do teto (hw:vcpus_max / maxcpus) em '
                             'uso; 100% = no limite. VMs sem hotplug não '
                             'aparecem.')
    p.append(vgauge)
    y += 8

    p.append(vms_table(i(), vm, y))
    return dashboard(
        'sleepcycle-vms', 'VMs - uso de vCPUs', p,
        [var_ds(), var_node(), var_vm(True)],
        'Todas as VMs do nó: vCPUs plugadas e em uso, uso de CPU nas '
        'janelas do sleepcycle e o resumo de cada uma.')


def vms_table(pid, vm, y):
    def q(ref, expr):
        return {'refId': ref, 'expr': expr, 'datasource': DS,
                'format': 'table', 'instant': True, 'range': False}

    share = ('sum by (vm_name) (sleepcycle_scale_share_ratio{%s,kind="%s",'
             'window="%s",stat="%s"})')
    vc = 'sum by (vm_name) (sleepcycle_scale_vcpus{%s,state="%s"})'
    queries = [
        q('A', 'max by (vm_name, vm_uuid, server_name, flavor) '
               '(nova_autocare_instance_info{%s})' % NODE),
        q('B', 'max by (vm_name) (nova_autocare_instance_enabled{%s})'
               % NODE),
        q('C', vc % (vm, 'online')),
        q('D', vc % (vm, 'boot')),
        q('E', vc % (vm, 'max')),
        q('F', 'sum by (vm_name) (sleepcycle_scale_target_vcpus{%s})' % vm),
        q('G', share % (vm, 'load', 'now', 'mean')),
        q('H', share % (vm, 'load', 'now', 'p5')),
        q('I', share % (vm, 'load', 'now', 'p95')),
        q('J', share % (vm, 'load', 'long', 'mean')),
        q('K', share % (vm, 'load', 'long', 'p5')),
        q('L', share % (vm, 'load', 'long', 'p95')),
        q('M', share % (vm, 'wait', 'now', 'mean')),
        q('N', share % (vm, 'idle', 'now', 'mean')),
        q('O', 'max by (vm_name, code) (sleepcycle_scale_status{%s} == 1)'
               % vm),
    ]
    names = {'Value #B': 'Autocare', 'Value #C': 'vCPUs', 'Value #D': 'Mín',
             'Value #E': 'Máx', 'Value #F': 'Alvo',
             'Value #G': 'Uso 1 s', 'Value #H': 'p5 1 s',
             'Value #I': 'p95 1 s', 'Value #J': 'Uso longo',
             'Value #K': 'p5 longo', 'Value #L': 'p95 longo',
             'Value #M': 'Espera', 'Value #N': 'Ocioso',
             'server_name': 'Servidor (nova)', 'vm_name': 'VM (libvirt)',
             'vm_uuid': 'UUID', 'flavor': 'Flavor', 'code': 'Situação'}
    order = ['server_name', 'vm_name', 'flavor', 'Value #B', 'Value #C',
             'Value #D', 'Value #E', 'Value #F', 'Value #G', 'Value #H',
             'Value #I', 'Value #J', 'Value #K', 'Value #L', 'Value #M',
             'Value #N', 'code', 'vm_uuid']
    exclude = {'Time': True, 'Value #A': True, 'Value #O': True}
    exclude.update({'Time %d' % n: True for n in range(1, 21)})
    pct = ['Uso 1 s', 'p5 1 s', 'p95 1 s', 'Uso longo', 'p5 longo',
           'p95 longo', 'Espera', 'Ocioso']
    overrides = [{'matcher': {'id': 'byName', 'options': name},
                  'properties': [
                      {'id': 'unit', 'value': 'percentunit'},
                      {'id': 'decimals', 'value': 1},
                      {'id': 'custom.cellOptions',
                       'value': {'type': 'color-text'}},
                      {'id': 'thresholds', 'value': load_thresholds()}]}
                 for name in pct[:6]]
    overrides += [{'matcher': {'id': 'byName', 'options': name},
                   'properties': [{'id': 'unit', 'value': 'percentunit'},
                                  {'id': 'decimals', 'value': 1}]}
                  for name in pct[6:]]
    overrides.append({'matcher': {'id': 'byName', 'options': 'Autocare'},
                      'properties': [{'id': 'mappings', 'value': [
                          {'type': 'value', 'options': {
                              '1': {'text': 'ligado', 'color': 'green'},
                              '0': {'text': 'desligado',
                                    'color': 'text'}}}]},
                          {'id': 'custom.cellOptions',
                           'value': {'type': 'color-text'}}]})
    overrides.append({'matcher': {'id': 'byName', 'options': 'VM (libvirt)'},
                      'properties': [{'id': 'links', 'value': [{
                          'title': 'Detalhes da VM',
                          'url': '/d/sleepcycle-vm/?${node:queryparam}'
                                 '&var-vm=${__value.raw}&${__url_time_range}'
                                 '&${ds:queryparam}'}]}]})
    overrides.append({'matcher': {'id': 'byName', 'options': 'UUID'},
                      'properties': [{'id': 'custom.width', 'value': 300}]})
    return {
        'id': pid, 'type': 'table', 'title': 'Todas as VMs agora',
        'description': 'Clique no nome libvirt para abrir os detalhes. Uso '
                       '= used + wait por vCPU plugada; p5/p95 = sub-amostras'
                       ' de 100 ms. Situação = código da regra do '
                       'sleepcycle.',
        'datasource': DS, 'gridPos': {'x': 0, 'y': y, 'w': 24, 'h': 10},
        'targets': queries,
        'transformations': [
            {'id': 'joinByField', 'options': {'byField': 'vm_name',
                                              'mode': 'outer'}},
            {'id': 'organize', 'options': {
                'excludeByName': exclude,
                'indexByName': {n: k for k, n in enumerate(order)},
                'renameByName': names}}],
        'fieldConfig': {'defaults': {'custom': {'align': 'auto'}},
                        'overrides': overrides},
        'options': {'showHeader': True, 'cellHeight': 'sm',
                    'sortBy': [{'displayName': 'Uso 1 s', 'desc': True}]}}


# ------------------------------------------------------------- one VM -----

def vm_dashboard():
    i = Ids()
    vm = '%s,vm_name="$vm"' % NODE
    vmre = '%s,vm_name=~"$vm"' % NODE
    p = []
    y = 0
    p.append(row(i(), 'Resumo', y))
    y += 1
    p.append(stat(i(), 'Servidor (nova)', targets(
        ('nova_autocare_instance_info{%s}' % vm,
         '{{server_name}} · {{flavor}}')), 0, y, w=5, text_mode='name',
        color='none'))
    p.append(stat(i(), 'Autocare', targets(
        ('nova_autocare_instance_enabled{%s}' % vm, '')), 5, y, w=2,
        color='background', mappings=[{'type': 'value', 'options': {
            '1': {'text': 'ligado', 'color': 'green'},
            '0': {'text': 'desligado', 'color': 'gray'}}}]))
    p.append(stat(i(), 'vCPUs plugadas', targets(
        ('sleepcycle_scale_vcpus{%s,state="online"}' % vm, '')), 7, y, w=2))
    p.append(stat(i(), 'Mín / Máx', targets(
        ('sleepcycle_scale_vcpus{%s,state="boot"}' % vm, 'mín'),
        ('sleepcycle_scale_vcpus{%s,state="max"}' % vm, 'máx')), 9, y, w=3,
        text_mode='value_and_name'))
    p.append(stat(i(), 'Uso agora (1 s)', targets(
        ('sleepcycle_scale_share_ratio{%s,kind="load",window="now",'
         'stat="mean"}' % vm, '')), 12, y, w=2, unit='percentunit',
        thresholds=load_thresholds()))
    p.append(stat(i(), 'Uso janela longa', targets(
        ('sleepcycle_scale_share_ratio{%s,kind="load",window="long",'
         'stat="mean"}' % vm, '')), 14, y, w=2, unit='percentunit',
        thresholds=load_thresholds()))
    p.append(stat(i(), 'Decisão', targets(
        ('sleepcycle_scale_decision{%s}' % vm, '')), 16, y, w=2,
        color='background', mappings=[{'type': 'value', 'options': {
            '1': {'text': 'UP', 'color': 'red'},
            '0': {'text': 'HOLD', 'color': 'blue'},
            '-1': {'text': 'DOWN', 'color': 'green'}}}]))
    p.append(stat(i(), 'Situação (código)', targets(
        ('sleepcycle_scale_status{%s} == 1' % vm, '{{code}}')), 18, y, w=4,
        text_mode='name', color='none'))
    p.append(stat(i(), 'Cooldown', targets(
        ('sleepcycle_scale_cooldown_remaining_seconds{%s}' % vm, '')), 22,
        y, w=2, unit='s', decimals=0))
    y += 4

    p.append(row(i(), 'vCPUs', y))
    y += 1
    p.append(timeseries(i(), 'vCPUs ao longo do tempo', targets(
        ('sleepcycle_scale_vcpus{%s,state="online"}' % vm, 'plugadas'),
        ('sleepcycle_scale_vcpus{%s,state="active"}' % vm,
         'ativas (rodaram na janela)'),
        ('sleepcycle_scale_target_vcpus{%s}' % vm, 'alvo do sleepcycle'),
        ('nova_autocare_instance_vcpus{%s,state="current"}' % vm,
         'nova: instance.vcpus'),
        ('sleepcycle_scale_vcpus{%s,state="boot"}' % vm, 'mínimo (boot)'),
        ('sleepcycle_scale_vcpus{%s,state="max"}' % vm, 'máximo')),
        0, y, w=12, h=9, step=True, mn=0, fill=0,
        overrides=[color('plugadas', 'green', 15),
                   dashed('alvo do sleepcycle', 'orange'),
                   dashed('mínimo (boot)', 'blue'),
                   dashed('máximo', 'red'),
                   color('nova: instance.vcpus', 'purple')],
        description='plugadas (libvirt/QEMU) e nova: instance.vcpus devem '
                    'coincidir; diferença = divergência entre o Nova e o '
                    'hypervisor.'))
    p.append(timeseries(i(), 'vCPUs em uso vs plugadas', targets(
        (busy('now', vm), 'em uso (janela de 1 s)'),
        (busy('long', vm), 'em uso (janela longa)'),
        ('sleepcycle_scale_vcpus{%s,state="online"}' % vm, 'plugadas')),
        12, y, w=12, h=9, mn=0, fill=0,
        overrides=[dashed('plugadas', 'green')],
        description='Uso médio (used + wait) vezes as vCPUs plugadas.'))
    y += 9

    p.append(row(i(), 'Uso de CPU (load = used + wait)', y))
    y += 1
    for x, window, label in ((0, 'now', 'janela de 1 s'),
                             (12, 'long', 'janela longa')):
        base = ('sleepcycle_scale_share_ratio{%s,kind="load",window="%s",'
                'stat="%%s"}' % (vm, window))
        p.append(timeseries(i(), 'Uso: %s (média, p5, p95)' % label,
            targets((base % 'p95', 'p95'), (base % 'mean', 'média'),
                    (base % 'p5', 'p5')) + thresholds_targets(68),
            x, y, w=12, h=9, unit='percentunit', mn=0, mx=1, fill=0,
            overrides=band('p95', 'p5') + [
                color('média', 'yellow'),
                dashed('T_up (sobe)', 'red'),
                dashed('T_down (desce)', 'blue')],
            description='Faixa = p5 a p95 das sub-amostras de 100 ms. UP '
                        'quando o p5 da janela de 1 s e a média longa '
                        'passam de T_up; DOWN quando os p95 ficam abaixo '
                        'de T_down.'))
    y += 9

    p.append(row(i(), 'Composição do tempo das vCPUs', y))
    y += 1
    comp = ('sleepcycle_scale_share_ratio{%s,kind="%%s",window="%%s",'
            'stat="mean"}' % vm)
    for x, window, label in ((0, 'now', 'janela de 1 s'),
                             (12, 'long', 'janela longa')):
        p.append(timeseries(i(), 'Usado / espera / ocioso: %s' % label,
            targets((comp % ('used', window), 'usado'),
                    (comp % ('wait', window), 'espera (sem CPU física)'),
                    (comp % ('idle', window), 'ocioso (halt)')),
            x, y, w=12, h=8, unit='percentunit', mn=0, mx=1, stack=True,
            fill=60, overrides=[color('usado', 'orange'),
                                color('espera (sem CPU física)', 'red'),
                                color('ocioso (halt)', 'green')],
            description='usado = executando; espera = pronta mas sem CPU '
                        'física (overcommit); ocioso = halt confirmado.'))
    y += 8

    p.append(row(i(), 'Por vCPU (sleepcycle export)', y))
    y += 1
    for x, kind, label in ((0, 'run', 'Execução por vCPU'),
                           (8, 'wait', 'Espera por vCPU'),
                           (16, 'idle', 'Ociosidade por vCPU')):
        p.append(timeseries(i(), label, targets(
            ('rate(sleepcycle_vcpu_%s_seconds_total{%s}[$__rate_interval])'
             % (kind, vm), 'vCPU {{vcpu}}')), x, y, w=8, h=8,
            unit='percentunit', mn=0, mx=1, fill=0,
            description='Fração do tempo de cada thread de vCPU, dos '
                        'contadores do sleepcycle export.'))
    y += 8

    p.append(row(i(), 'Decisões do sleepcycle e Autocare', y))
    y += 1
    p.append(timeseries(i(), 'Decisões por minuto', targets(
        ('sum by (decision) (increase(sleepcycle_scale_decisions_total{%s}'
         '[1m]))' % vm, '{{decision}}')), 0, y, w=8, h=8, stack=True,
        fill=60, overrides=[color('UP', 'red'), color('DOWN', 'green'),
                            color('HOLD', 'blue')]))
    timeline = {
        'id': i(), 'type': 'state-timeline', 'title': 'Código da regra',
        'datasource': DS, 'gridPos': {'x': 8, 'y': y, 'w': 8, 'h': 8},
        'targets': [target('sleepcycle_scale_status{%s} == 1' % vm,
                           '{{code}}')],
        'fieldConfig': {'defaults': {
            'color': {'mode': 'palette-classic'},
            'mappings': [{'type': 'value', 'options': {
                '1': {'text': ' '}}}]}, 'overrides': []},
        'options': {'showValue': 'never', 'mergeValues': True,
                    'rowHeight': 0.8, 'legend': {'showLegend': False}}}
    p.append(timeline)
    p.append(timeseries(i(), 'Confirmação pendente e cooldown', targets(
        ('sleepcycle_scale_pending_confirmations{%s}' % vm,
         'confirmações seguidas'),
        ('sleepcycle_scale_pending{%s}' % vm, 'pendente (1 UP, -1 DOWN)'),
        ('sleepcycle_scale_cooldown_remaining_seconds{%s}' % vm,
         'cooldown (s)')), 16, y, w=8, h=8, step=True, fill=0,
        description='O sleepcycle só age depois de K decisões iguais '
                    'seguidas e espera o cooldown depois de agir.'))
    y += 8
    p.append(timeseries(i(), 'Autocare (nova-compute): decisões tratadas',
        targets(('sum by (decision, result) (increase('
                 'nova_autocare_actions_total{%s}[5m]))' % vm,
                 '{{decision}} {{result}}')), 0, y, w=12, h=8, fill=40,
        stack=True,
        description='applied = aplicada pela API do Nova; refused = quota '
                    'ou sem capacidade; busy = tarefa em andamento; '
                    'autocare_off = Autocare desligado na VM.'))
    p.append(timeseries(i(), 'Amostras da janela longa', targets(
        ('sleepcycle_scale_long_window_span_seconds{%s}' % vm,
         'tempo coberto (s)'),
        ('sleepcycle_scale_long_window_samples{%s}' % vm, 'sub-amostras')),
        12, y, w=12, h=8, fill=0,
        description='A janela longa recomeça a cada mudança de vCPUs; o '
                    'sleepcycle só decide depois de --acc-min segundos.'))

    annotations = [
        {'name': 'Autocare aplicou', 'datasource': DS, 'enable': True,
         'iconColor': 'purple',
         'expr': 'increase(nova_autocare_actions_total{%s,'
                 'result="applied"}[1m]) > 0' % vmre,
         'titleFormat': 'Autocare: {{decision}} aplicado',
         'step': '30s'},
        {'name': 'Mudança de vCPUs', 'datasource': DS, 'enable': True,
         'iconColor': 'orange',
         'expr': 'changes(sleepcycle_scale_vcpus{%s,state="online"}[30s])'
                 ' > 0' % vmre,
         'titleFormat': 'vCPUs mudaram', 'step': '15s'},
    ]
    return dashboard(
        'sleepcycle-vm', 'VM - detalhes', p,
        [var_ds(), var_node(), var_vm(False)],
        'Uma VM em detalhe: vCPUs, uso (média, p5, p95) nas janelas do '
        'sleepcycle, composição do tempo, uso por vCPU, decisões e o que o '
        'Autocare do Nova aplicou.', annotations)


# ------------------------------------------------------ nova Autocare -----

def autocare_dashboard():
    i = Ids()
    vm = '%s,vm_name=~"$vm"' % NODE
    autocare_on = (' and on(instance, vm_name) '
                   '(nova_autocare_instance_enabled{%s} == 1)' % NODE)
    p = [
        stat(i(), 'sleepcycle alcançável pelo nova-compute', targets(
            ('min(nova_autocare_sleepcycle_up{%s})' % NODE, '')), 0, 0,
            w=6, color='background', mappings=[{'type': 'value', 'options': {
                '0': {'text': 'FORA', 'color': 'red'},
                '1': {'text': 'OK', 'color': 'green'}}}]),
        stat(i(), 'Instâncias com Autocare', targets(
            ('sum(nova_autocare_instance_enabled{%s})' % NODE, '')), 6, 0,
            w=6),
        stat(i(), 'Aplicadas no período', targets(
            ('sum(increase(nova_autocare_actions_total{%s,result="applied"}'
             '[$__range])) or vector(0)' % NODE, '')), 12, 0, w=6,
            decimals=0),
        stat(i(), 'Recusadas no período (quota / capacidade)', targets(
            ('sum(increase(nova_autocare_actions_total{%s,result="refused"}'
             '[$__range])) or vector(0)' % NODE, '')), 18, 0, w=6,
            decimals=0),
        timeseries(i(), 'vCPUs das instâncias com Autocare', targets(
            (named('sleepcycle_scale_vcpus{%s,state="online"}%s'
                   % (vm, autocare_on)), '{{server_name}}')), 0, 4, h=8,
            step=True, mn=0, fill=0),
        timeseries(i(), 'Uso das instâncias com Autocare (janela longa)',
            targets((named('sleepcycle_scale_share_ratio{%s,kind="load",'
                           'window="long",stat="mean"}%s'
                           % (vm, autocare_on)), '{{server_name}}')) +
            thresholds_targets(66), 12, 4, h=8, unit='percentunit',
            mn=0, mx=1, fill=0,
            overrides=[dashed('T_up (sobe)', 'red'),
                       dashed('T_down (desce)', 'blue')]),
        timeseries(i(), 'Decisões tratadas pelo nova-compute, por resultado '
            '(5 min)', targets(
                ('sum by (result) (increase(nova_autocare_actions_total{%s}'
                 '[5m]))' % vm, '{{result}}')), 0, 12, h=8, stack=True,
            fill=40),
        timeseries(i(), 'UP / DOWN aplicados (5 min)', targets(
            (named('sum by (instance, vm_name, decision) (increase('
                   'nova_autocare_actions_total{%s,result="applied"}[5m]))'
                   % vm), '{{server_name}} {{decision}}')), 12, 12, h=8,
            fill=0),
        timeseries(i(), 'Divergência Nova x hypervisor (vCPUs)', targets(
            (named('sum by (instance, vm_name) (nova_autocare_instance_vcpus'
                   '{%s,state="current"}) - on(instance, vm_name) sum by '
                   '(instance, vm_name) (sleepcycle_scale_vcpus{%s,'
                   'state="online"})' % (vm, vm)), '{{server_name}}')),
            0, 20, w=24, h=7, step=True, fill=0,
            description='instance.vcpus no Nova menos vCPUs plugadas no '
                        'QEMU. Deve ficar em 0 (picos curtos durante um '
                        'hotplug são normais).'),
    ]
    return dashboard(
        'nova-autocare', 'nova Autocare', p,
        [var_ds(), var_node(), var_vm(True)],
        'O que o nova-compute fez com as decisões do sleepcycle.')


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, dash in (('sleepcycle-vms.json', vms_dashboard()),
                       ('sleepcycle-vm.json', vm_dashboard()),
                       ('nova-autocare.json', autocare_dashboard())):
        with open(os.path.join(OUT, name), 'w') as f:
            json.dump(dash, f, indent=2, ensure_ascii=False)  # noqa: N324
            f.write('\n')
        print('wrote', name)


if __name__ == '__main__':
    main()
