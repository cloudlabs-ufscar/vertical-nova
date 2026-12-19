.. -*- rst -*-

Change Server vCPUs Live (setVcpus Action)
==========================================

.. rest_method:: POST /servers/{server_id}/action

.. versionadded:: 2.105

Change the number of vCPUs of a server live, without reboot (vCPU hotplug).

Only servers of a *vertical* flavor accept this action: a flavor whose
``hw:vcpus_max`` extra spec is greater than its ``vcpus``. The flavor
``vcpus`` is the minimum (the server boots with it, and vCPUs present at boot
cannot be unplugged) and ``hw:vcpus_max`` is the maximum. An image can lower
the maximum with the ``hw_vcpus_max`` property.

The request takes an absolute number of vCPUs, so repeating it is
idempotent. The action is asynchronous: the response means the request was
accepted; follow it with the ``set_vcpus`` instance action and the
``vcpus_current`` field of the server.

When growing, the ``cores`` quota is checked and, with the ``current``
Placement strategy (``hw:vcpus_placement`` or ``[compute]
vcpus_placement_strategy``), the extra VCPU is claimed in Placement *before*
the hotplug. When shrinking, the capacity is released after the unplug. With
the ``max`` strategy the maximum stays allocated for the whole life of the
server.

The guest operating system must bring hotplugged vCPUs online (for example
with a udev rule).

Policy defaults enable only users with the member role or administrators
(``os_compute_api:servers:set_vcpus``).

Normal response codes: 202

Error response codes: badRequest(400), unauthorized(401), forbidden(403),
itemNotFound(404), conflict(409)

* 400 is returned if the server flavor is not vertical, or ``vcpus`` is
  outside ``[vcpus_min, vcpus_max]``.
* 409 is returned if the server is not ``ACTIVE``, has a task in progress or
  is locked, if growing would exceed the ``cores`` quota, or if its compute
  host does not have the VCPU capacity in Placement.

Request
-------

.. rest_parameters:: parameters.yaml

  - server_id: server_id_path
  - setVcpus: setVcpus
  - vcpus: setVcpus_vcpus

**Example Change server vCPUs: JSON request**

.. literalinclude:: ../../doc/api_samples/servers/v2.105/server-action-set-vcpus.json
   :language: javascript

Response
--------

No body is returned on a successful submission.
