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

"""``openstack nova sleepcycle tui attach``.

On each compute node, ``sleepcycle-scale.service`` runs ``sleepcycle
scale`` inside a tmux session, so its live view (TUI) keeps running and
can be watched at any time. This command attaches to that session.
"""

import os
import shlex
import socket
import sys

from osc_lib.command import command
from osc_lib import exceptions

TUI_SOCKET = '/run/sleepcycle/tui.sock'
TUI_SESSION = 'sleepcycle'


def _is_local(host):
    if not host:
        return True
    names = {'localhost', '127.0.0.1', socket.gethostname(),
             socket.getfqdn(), socket.gethostname().split('.')[0]}
    return host in names


class AttachSleepcycleTui(command.Command):
    """Attach to the sleepcycle live view (TUI) of a compute node.

    Shows sleepcycle working: every VM of the node with its vCPU load, the
    long window and the UP/DOWN/HOLD decisions that nova-compute applies to
    the instances with Autocare on. Read-only by default; detach with
    Ctrl-b d. Run it on the compute node, or give --host to reach one over
    SSH.
    """

    # talks to tmux, not to any OpenStack API: no keystone token needed
    auth_required = False

    def get_parser(self, prog_name):
        parser = super().get_parser(prog_name)
        parser.add_argument(
            '--host', metavar='<compute-host>',
            help='Compute node to attach to (default: this machine; '
                 'another host is reached with "ssh -t")')
        parser.add_argument(
            '--interactive', action='store_true',
            help='Let the keys reach sleepcycle: "v" + a VM name or id '
                 'shows it in detail, "p" goes back to the list. Needs '
                 'root (sudo). "q" stops sleepcycle; the service starts '
                 'it again within seconds')
        parser.add_argument(
            '--socket', metavar='<path>', default=TUI_SOCKET,
            help='tmux socket of the sleepcycle session (default %s)'
                 % TUI_SOCKET)
        return parser

    def _command(self, parsed_args, local):
        tmux = ['tmux', '-S', parsed_args.socket, 'attach-session', '-t',
                TUI_SESSION]
        if not parsed_args.interactive:
            tmux.append('-r')
        need_root = parsed_args.interactive or (
            local and not os.access(parsed_args.socket, os.R_OK | os.W_OK))
        if need_root and (not local or os.geteuid() != 0):
            tmux = ['sudo'] + tmux
        if local:
            return tmux
        return ['ssh', '-t', parsed_args.host, shlex.join(tmux)]

    def take_action(self, parsed_args):
        local = _is_local(parsed_args.host)
        if local and not os.path.exists(parsed_args.socket):
            raise exceptions.CommandError(
                'sleepcycle is not running on this host (no %s). Check '
                '"systemctl status sleepcycle-scale", or use --host '
                '<compute-host>.' % parsed_args.socket)
        cmd = self._command(parsed_args, local)
        mode = 'interactive' if parsed_args.interactive else 'read-only'
        sys.stderr.write('Attaching to sleepcycle (%s); detach with '
                         'Ctrl-b d\n' % mode)
        sys.stderr.flush()
        try:
            os.execvp(cmd[0], cmd)
        except OSError as e:
            raise exceptions.CommandError('Cannot run %s: %s' % (cmd[0], e))
