=====================================
Vertical scaling: live vCPU changes
=====================================

.. versionadded:: 2.105 (vertical scaling fork)

Instances of a *vertical* flavor can change their number of vCPUs live,
without reboot, within limits defined by the flavor. This uses vCPU hotplug
and is only supported by the libvirt driver with the ``kvm`` or ``qemu``
virt types.

Concepts
--------

``vcpus_min``
  The flavor ``vcpus``. The instance always boots with it: vCPUs present at
  boot cannot be unplugged, so this is the floor.

``vcpus_max``
  The ``hw:vcpus_max`` flavor extra spec, the ceiling of live vCPUs. An image
  can lower it with the ``hw_vcpus_max`` property (for example set it to the
  flavor ``vcpus`` for an operating system without CPU hotplug), never raise
  it.

``vcpus_current``
  The vCPUs plugged now, stored in the instance record (``instance.vcpus``).
  The domain is always regenerated from it, so hard reboots, stop/start and
  live migrations keep it.

A flavor is vertical when ``hw:vcpus_max`` is greater than its ``vcpus``.
Static flavors behave exactly as before and produce the same domain XML.

Creating a vertical flavor
--------------------------

.. code-block:: console

   $ openstack flavor create --vcpus 2 --ram 2048 --disk 10 m1.vertical.2-8
   $ openstack flavor set --property hw:vcpus_max=8 m1.vertical.2-8

In Horizon use *Admin > Compute > Vertical Flavors*, or the *Update Metadata*
action of any flavor (the ``OS::Compute::VerticalScaling`` metadata
definitions must be loaded with ``glance-manage db_load_metadefs``).

The following combinations are refused (HTTP 400): CPU pinning (dedicated or
mixed ``hw:cpu_policy``, ``resources:PCPU``), ``hw:cpu_realtime``, more than
one guest NUMA node, and ``hw:cpu_cores``/``hw:cpu_threads`` other than 1.
The guest topology is one socket per vCPU, so every hotplug adds exactly one
vCPU.

Vertical flavors are scheduled only to compute nodes that report the
``CUSTOM_VCPU_HOTPLUG`` trait, which libvirt compute nodes do automatically.

Changing the vCPUs of an instance
---------------------------------

With compute API microversion 2.105:

.. code-block:: console

   $ curl -X POST -H "X-Auth-Token: $TOKEN" \
       -H "OpenStack-API-Version: compute 2.105" \
       -H "Content-Type: application/json" \
       -d '{"setVcpus": {"vcpus": 4}}' \
       $COMPUTE_URL/servers/$SERVER_ID/action

Or with the ``openstack`` commands added by the OpenStackClient plugin in
``nova/osc`` (available wherever nova is installed next to the client, as in
DevStack):

.. code-block:: console

   $ openstack flavor vertical create m1.vertical --vcpus-min 2 --vcpus-max 8 --ram 2048
   $ openstack server vcpus set my-server 4 --wait
   $ openstack server vcpus show my-server
   $ openstack server vcpus list --all-projects --vertical
   $ openstack flavor vertical list
   $ openstack flavor vertical set m1.vertical --vcpus-max 12 --placement max

In Horizon use the *Change vCPUs* instance action. ``GET /servers/{id}``
returns ``vcpus_current``, ``vcpus_min`` and ``vcpus_max``. Every change is
recorded as the ``set_vcpus`` instance action and emits the
``instance.set_vcpus.start``/``.end``/``.error`` versioned notifications,
which carry ``vcpus_old``, ``vcpus_new`` and ``vcpus_max``.

The policy ``os_compute_api:servers:set_vcpus`` defaults to project members
and administrators.

Placement and quota
-------------------

The VCPU allocation in Placement follows one of two strategies, set per
flavor with ``hw:vcpus_placement`` or for the whole cloud with
:oslo.config:option:`compute.vcpus_placement_strategy`:

``current`` (default)
  Placement holds the vCPUs the instance has now. When growing, nova-api
  claims the extra VCPU in Placement *before* the compute host hotplugs
  anything, so a full host returns HTTP 409 without touching the guest. When
  shrinking, the capacity is released after the unplug succeeded. This gives
  density: unused capacity goes back to the pool.

``max``
  Placement holds ``hw:vcpus_max`` for the whole life of the instance.
  Growing never fails for capacity, but nothing is gained in density.

Growing also checks the ``cores`` quota (HTTP 409 when exceeded). With
legacy quotas the usage is counted from ``instance.vcpus``, i.e. the current
vCPUs. With the ``max`` strategy, enable
:oslo.config:option:`quota.count_usage_from_placement` to count the reserved
maximum instead.

:oslo.config:option:`compute.max_vcpus_per_instance` caps ``hw:vcpus_max``.

Lifecycle
---------

* Soft/hard reboot, stop/start, shelve without offload: the current vCPUs
  are kept.
* Live migration and cold migration (same flavor): the destination claims
  the current vCPUs.
* Resize: the instance starts the new flavor at its minimum. A resize revert
  restores the vCPUs it had before.
* Evacuate and unshelve of an offloaded instance: the instance is recreated
  with the flavor minimum.
* ``nova-manage placement heal_allocations`` recreates missing allocations
  with the current vCPUs.

Preparing guest images
----------------------

The hypervisor hotplugs the vCPU, but the guest must bring it online. Ubuntu
on KVM leaves hotplugged vCPUs offline. Add a udev rule to the image, or
deliver it with cloud-init vendor data:

.. code-block:: none

   # /etc/udev/rules.d/99-cpu-hotplug.rules
   SUBSYSTEM=="cpu", ACTION=="add", TEST=="online", ATTR{online}=="0", ATTR{online}="1"

The ``qemu-guest-agent`` is not needed for hotplug; it only helps to verify,
from the host, which vCPUs the guest brought online (``virsh guestvcpus``).

Upgrade
-------

The ``set_vcpus`` compute RPC method needs compute RPC API 6.6 (service
version 75). Upgrade all compute services before letting users call
microversion 2.105; older computes refuse the action.

Not covered yet
---------------

Elastic memory (virtio-mem), CPU pinning, multi-NUMA guests and the
Prometheus metrics of the PATCH-GUIDE are not implemented.
