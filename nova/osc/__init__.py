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

"""OpenStackClient plugin for vertical scaling (live vCPU changes).

The commands live in this repository (and not in python-openstackclient)
because the feature, compute API microversion 2.105, only exists in this
fork. They are registered through the ``openstack.cli.extension`` entry
point, so they show up in ``openstack`` once nova is installed in the same
Python environment.
"""
