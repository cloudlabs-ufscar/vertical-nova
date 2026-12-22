# Escalonamento vertical de vCPU no Nova (fork CloudLabs)

Este documento descreve as mudanças feitas neste repositório (branch `dev`,
base `stable/2026.2`) para que uma instância possa **mudar de número de vCPUs
ao vivo, sem reboot**, dentro de limites definidos no flavor, com quota e
Placement contabilizando a capacidade de verdade. Ele segue o `PATCH-GUIDE.md`
(passos 1, 2, 3 e 6 e as notificações do passo 4).

Repositórios relacionados: o Glance traz os *metadefs* (UI de extra specs) e
o Horizon traz o painel e a ação na instância; cada um tem o seu
`VERTICAL-SCALING.md`.

| Commit | Conteúdo |
|---|---|
| `9f28ab8070` | Implementação, testes, api-ref e release note |
| `d80adfaca9` | Guia de administração (`doc/source/admin/vertical-scaling.rst`) |
| branch `docs/vertical-scaling` | Este documento |
| branch `feature/autocare-sleepcycle` | Autocare: integração do sleepcycle ao nova-compute (`nova/compute/autocare.py`, `tools/sleepcycle/`, `openstack nova sleepcycle tui attach`) |
| branch `feature/osc-vertical-scaling` | Comandos nativos `openstack server vcpus` e `openstack flavor vertical` (plugin em `nova/osc/`) |

---

## 1. Conceitos

| Termo | Significado |
|---|---|
| `vcpus_min` | O `vcpus` do flavor. A instância **sempre boota com ele**: vCPUs presentes no boot não podem ser removidas ao vivo (o libvirt recusa), então o mínimo é o boot. |
| `vcpus_max` | Extra spec `hw:vcpus_max`: teto de vCPUs ao vivo. A propriedade de imagem `hw_vcpus_max` só pode **reduzir** esse teto. |
| `vcpus_current` | vCPUs plugadas agora. Guardado em `instance.vcpus` no banco do Nova, que é a fonte de verdade: o XML do domínio é sempre regenerado a partir dele. |
| flavor vertical | Flavor com `hw:vcpus_max > vcpus`. Os demais são estáticos e **se comportam exatamente como antes** (mesmo XML, mesma alocação). |

## 2. O que mudou, como e por quê

### 2.1 Flavor e imagem

**O quê.** Dois extra specs novos e uma propriedade de imagem nova:

- `hw:vcpus_max` (inteiro ≥ 2): teto de vCPUs ao vivo.
- `hw:vcpus_placement` (`current` | `max`): estratégia de Placement (seção 2.5).
- Propriedade de imagem `hw_vcpus_max` (inteiro): reduz o teto do flavor
  (por exemplo, igual ao `vcpus` para um SO sem hotplug de CPU).

**Como.**

- `nova/api/validation/extra_specs/hw.py`: validadores dos dois extra specs.
  Desde a microversão 2.86 o Nova recusa chaves desconhecidas no namespace
  `hw:`, então registrar o validador é obrigatório.
- `nova/virt/hardware.py`: funções centrais usadas por todas as camadas:
  `get_vcpus_max()`, `get_vcpus_current()`, `get_vcpus_placement_strategy()`,
  `get_vcpus_allocation()` e `validate_vertical_flavor()`.
- `validate_vertical_flavor()` aplica as regras que precisam do flavor
  inteiro (o validador por chave não consegue): `max > vcpus`, `max ≤ [compute]
  max_vcpus_per_instance`, e recusa pinning (`hw:cpu_policy=dedicated|mixed`,
  `resources:PCPU`), realtime, mais de um nó NUMA e `hw:cpu_cores` /
  `hw:cpu_threads` diferentes de 1. Ela é chamada na API de extra specs
  (`flavors_extraspecs.py`) e na criação/resize/rebuild de servidor
  (`compute/api.py`, `_validate_flavor_image_nostatus`).
- `nova/objects/image_meta.py`: campo `hw_vcpus_max` (ImageMetaProps 1.45,
  ImageMetaPropsPayload 1.21).

**Por quê.** Uma fonte única para cada número (mínimo = `vcpus`, máximo =
extra spec) evita inconsistência. Pinning, realtime e multi-NUMA exigem regras
próprias de reserva e distribuição de vCPUs plugadas e ficaram para depois.
O namespace `hw:` (em vez de um próprio) é o caminho aceitável upstream.

### 2.2 Driver libvirt (geração do domínio e hotplug)

**O quê.** O domínio de uma instância vertical nasce com espaço para o teto:
`<vcpu current='C'>MAX</vcpu>`, que vira `-smp C,maxcpus=MAX` no QEMU.

**Como.**

- `nova/virt/libvirt/config.py`: atributo `vcpus_current` em
  `LibvirtConfigGuest`; o atributo `current` só é emitido quando é menor que
  o teto (flavor estático: XML idêntico ao de antes).
- `nova/virt/libvirt/driver.py` (`_get_guest_config`): `guest.vcpus = MAX` e
  `guest.vcpus_current = instance.vcpus`. Para instâncias com NUMA implícita
  (por exemplo hugepages) a única célula passa a declarar `0..MAX-1`.
- `nova/virt/hardware.py` (`_get_desirable_cpu_topologies`): para flavor
  vertical a topologia é `sockets=MAX, cores=1, threads=1`.
- `nova/virt/libvirt/guest.py`: `Guest.set_vcpus()` chama
  `virDomainSetVcpusFlags(N, AFFECT_LIVE | AFFECT_CONFIG)` e
  `Guest.get_vcpus_count()`.
- `nova/virt/driver.py` / `fake.py`: método opcional `set_vcpus()` na
  interface `ComputeDriver` (`NotImplementedError` por padrão).
- O driver reporta o trait `CUSTOM_VCPU_HOTPLUG` (virt types `kvm`/`qemu`).

**Por quê.** Com `cores > 1` o hotplug passaria a ser por socket inteiro
(várias vCPUs por vez); um socket por vCPU mantém a granularidade de 1 vCPU,
que foi a configuração validada no laboratório. `AFFECT_CONFIG` mantém o XML
persistente do libvirt coerente, mas como o Nova regenera o XML no hard
reboot, a fonte de verdade é o banco (`instance.vcpus`).

### 2.3 API (microversão 2.105)

**O quê.** Ação nova `setVcpus` e campos novos nas respostas de servidor
(detalhes na seção 3).

**Como.**

- `nova/api/openstack/compute/servers.py`: `_action_set_vcpus`, com
  `@wsgi.api_version("2.105")`, schema de request/response e mapeamento de
  erros (400/409).
- `nova/api/openstack/compute/schemas/servers.py`: schema `set_vcpus` e
  schemas de resposta `*_v2105` (show, detail, update, rebuild).
- `nova/api/openstack/compute/views/servers.py`: `vcpus_current`,
  `vcpus_min`, `vcpus_max` a partir da 2.105.
- `nova/api/openstack/api_version_request.py`: máxima passa a 2.105;
  histórico em `rest_api_version_history.rst`.
- `nova/policies/servers.py`: política `os_compute_api:servers:set_vcpus`,
  padrão `PROJECT_MEMBER_OR_ADMIN`.

**Por quê.** Mudar vCPUs pela API do Nova (e não direto no libvirt) é o que
mantém quota, Placement, banco, auditoria e notificações coerentes. O alvo é
absoluto (`vcpus: N`), portanto idempotente. Membros do projeto podem usar a
ação porque o teto e a quota já limitam o que pode ser pedido.

### 2.4 Fluxo da operação (API → compute)

```
nova-api (compute/api.py: set_vcpus)
  ├─ valida: flavor vertical, min ≤ N ≤ max, ACTIVE, sem task, não bloqueada
  ├─ task_state = setting_vcpus  (serializa pedidos concorrentes)
  ├─ se N > atual: quota de cores (legado ou unified limits)
  │                + claim no Placement (estratégia current) → 409 se faltar
  ├─ instance action "set_vcpus"
  └─ RPC cast set_vcpus (compute RPC 6.6)

nova-compute (compute/manager.py: set_vcpus)
  ├─ notificação instance.set_vcpus.start
  ├─ driver.set_vcpus (hotplug/unplug)
  │     falhou e N > atual → devolve a alocação ao valor anterior, .error
  ├─ instance.vcpus = N; task_state = None
  ├─ se N < atual: libera a alocação no Placement (depois do unplug)
  └─ notificação instance.set_vcpus.end
```

**Arquivos.** `nova/compute/api.py` (`set_vcpus`, `_check_quota_for_vcpus`),
`nova/compute/rpcapi.py` (6.6), `nova/compute/manager.py` (`set_vcpus` e
auxiliares), `nova/compute/utils.py` (`set_vcpu_allocation`,
`notify_about_instance_set_vcpus`), `nova/compute/task_states.py`,
`nova/compute/instance_actions.py`, `nova/objects/service.py` (versão 75),
`nova/limit/placement.py` (`enforce_vcpus_delta`), `nova/exception.py`
(`InstanceNotVertical`, `VCPUsOutOfRange`, `VerticalFlavorInvalid`,
`VCPUAllocationFailed`).

**Por quê (decisões).**

- **Capacidade antes da ação.** Para subir, a capacidade é reservada
  **antes** do hotplug; para descer, o hotplug acontece **antes** de liberar.
  Uma falha no meio sempre deixa a VM com menos do que o reservado, nunca
  com mais.
- **Claim no `nova-api`, não no compute.** O guia sugere o claim no compute,
  mas assim o 409 de "host cheio" chegaria só como falha assíncrona. Fazendo
  na API o cliente recebe o 409 na hora, sem que a VM seja tocada.
- **`instance.vcpus` como valor atual** (e não `system_metadata`): é o campo
  que a quota legada e o uso local já leem.
- **Novo `task_state` `setting_vcpus`.** Ele entra no enum usado pelo
  `InstancePayload` das notificações, o que obrigou a subir a versão de todos
  os payloads de instância (InstancePayload 1.10 etc.) e das amostras em
  `doc/notification_samples`.

### 2.5 Placement e quota

| Estratégia | VCPU alocada | Subir pode falhar? | Ganho de densidade |
|---|---|---|---|
| `current` (padrão) | as vCPUs atuais; acompanha cada mudança | sim, 409 se o host lotar | sim |
| `max` | `hw:vcpus_max` o tempo todo | não | não |

- Escolha por flavor (`hw:vcpus_placement`) ou para a nuvem
  (`[compute] vcpus_placement_strategy`).
- `nova/scheduler/utils.py`: a requisição ao Placement pede `VCPU = max` na
  estratégia `max` e exige o trait `CUSTOM_VCPU_HOTPLUG` para flavors
  verticais. `resources:VCPU` explícito no flavor continua tendo prioridade.
- `nova/compute/utils.py` (`set_vcpu_allocation`): troca só o `VCPU` do
  provider que o tem, preservando o resto e usando `consumer_generation`
  (uma nova tentativa em caso de conflito).
- Quota de `cores`: checada a cada subida. Com a quota legada o uso vem de
  `instance.vcpus` (o atual). Na estratégia `max`, para contar o teto, use
  `[quota] count_usage_from_placement = true`.

**Por quê.** A estratégia `current` é a que entrega o valor do escalonamento
vertical (capacidade não usada volta ao pool); a `max` existe para quem prefere
nunca ver um 409 ao subir.

### 2.6 Ciclo de vida

| Operação | Comportamento | Onde |
|---|---|---|
| reboot soft/hard, stop/start | mantém as vCPUs atuais (XML regenerado de `instance.vcpus`) | driver |
| migração ao vivo | o destino reserva as vCPUs atuais | `conductor/tasks/live_migrate.py` |
| migração a frio (mesmo flavor) | o destino reserva as vCPUs atuais | `conductor/tasks/migrate.py` |
| resize | começa no mínimo do flavor novo | (comportamento existente) |
| resize revert | restaura as vCPUs de antes a partir da alocação revertida | `manager._restore_vcpus_from_allocations` |
| evacuate / unshelve (offloaded) | a VM é recriada com o mínimo | `manager._reset_vcpus_to_min` |
| rebuild | mantém as vCPUs atuais | — |
| `nova-manage placement heal_allocations` | recria alocações faltantes com o atual | `nova/cmd/manage.py` |

Nas migrações, `scheduler_utils.request_current_vcpus()` faz o scheduler pedir
`VCPU = atual` usando uma cópia do flavor só em memória (nunca persistida).
O resource tracker (`_get_usage_dict`) também passou a contar o atual.

### 2.7 Configuração (nova.conf)

| Opção | Padrão | Efeito |
|---|---|---|
| `[compute] vcpus_placement_strategy` | `current` | estratégia de Placement padrão (`current` ou `max`) |
| `[compute] max_vcpus_per_instance` | `0` (sem limite) | teto aceito para `hw:vcpus_max` |

### 2.8 Observabilidade

- **Instance action** `set_vcpus` em `GET /servers/{id}/os-instance-actions`,
  com usuário, horário e resultado: a trilha de auditoria.
- **Notificações versionadas** `instance.set_vcpus.start` / `.end` / `.error`,
  com o payload da instância mais `vcpus_old`, `vcpus_new` e `vcpus_max`
  (`InstanceActionSetVcpusPayload` 1.0). São emitidas quando
  `[notifications] notification_format` é `versioned` ou `both`.

### 2.9 Testes

- `nova/tests/unit/compute/test_vertical_scaling.py`: 56 testes (helpers de
  `hardware`, XML do libvirt, `Guest.set_vcpus`, scheduler, claim no Placement,
  `compute/api.set_vcpus`, `manager.set_vcpus`, ciclo de vida).
- `nova/tests/functional/libvirt/test_vertical_scaling.py`: 10 testes de
  ponta a ponta com o driver libvirt sobre o libvirt falso (trait, boot com o
  mínimo, subir/descer, hard reboot, 400 fora da faixa, 409 com host cheio e
  com quota, estratégia `max`, validação de flavor).
- Testes de API (`test_servers.py`), hashes de versão de objetos e
  notificações, amostras de notificação e de versão da API atualizados.
- Suíte unitária completa: 16.638 testes, 0 falhas. O libvirt falso
  (`nova/tests/fixtures/libvirt.py`) imita o comportamento visto no
  laboratório: não remove vCPUs do boot e não passa do teto.

---

## 3. Comandos novos

### 3.1 API REST

**Mudar as vCPUs de um servidor** (assíncrono):

```http
POST /v2.1/servers/{server_id}/action
OpenStack-API-Version: compute 2.105
Content-Type: application/json

{"setVcpus": {"vcpus": 4}}
```

| Código | Quando |
|---|---|
| 202 | aceito; acompanhe pela instance action `set_vcpus` e pelo `vcpus_current` |
| 400 | flavor estático, `vcpus` fora de `[vcpus_min, vcpus_max]` ou corpo inválido |
| 403 | política `os_compute_api:servers:set_vcpus` |
| 404 | servidor não existe, ou microversão < 2.105 |
| 409 | servidor não `ACTIVE`, com task em andamento ou bloqueado; quota de `cores` excedida; sem capacidade de VCPU no host (estratégia `current`) |

**Consultar as vCPUs**: a partir da 2.105, `GET /servers/{id}`,
`GET /servers/detail`, `PUT /servers/{id}` e o rebuild devolvem:

```json
{"server": {"vcpus_current": 3, "vcpus_min": 2, "vcpus_max": 8, "...": "..."}}
```

`vcpus_max` é `null` para flavors estáticos.

Exemplo com `curl` (credenciais carregadas com `source openrc`):

```sh
TOKEN=$(openstack token issue -f value -c id)
NOVA=$(openstack endpoint list --service compute --interface public -f value -c URL)
curl -s -X POST -H "X-Auth-Token: $TOKEN" \
     -H "OpenStack-API-Version: compute 2.105" -H "Content-Type: application/json" \
     -d '{"setVcpus": {"vcpus": 4}}' "$NOVA/servers/$SERVER_ID/action"
curl -s -H "X-Auth-Token: $TOKEN" -H "OpenStack-API-Version: compute 2.105" \
     "$NOVA/servers/$SERVER_ID" | python3 -m json.tool | grep vcpus_
```

Documentação completa da API: `api-ref/source/servers-action-set-vcpus.inc`.

### 3.2 Comandos nativos do `openstack` (plugin)

O `python-openstackclient` não conhece a ação `setVcpus` nem os campos da
2.105. Este repositório traz um **plugin do openstackclient** (`nova/osc/`,
registrado no `pyproject.toml` pelo entry point `openstack.cli.extension`),
então os comandos aparecem no próprio `openstack` sempre que o nova está
instalado no mesmo ambiente Python, como no DevStack (`/opt/stack/data/venv`).
Eles seguem a convenção do openstackclient (nome do recurso, não do serviço)
e aceitam as opções comuns: `-f json|yaml|value`, `-c COLUNA`, `--os-cloud`.

| Comando | Faz |
|---|---|
| `openstack server vcpus set <server> <vcpus> [--wait] [--timeout S]` | muda as vCPUs ao vivo (alvo absoluto); com `--wait`, espera e falha se a mudança falhar |
| `openstack server vcpus show <server>` | vCPUs atuais, mínimo, máximo, estado e tarefa |
| `openstack server vcpus list [--all-projects] [--vertical] [--long]` | lista servidores com as vCPUs |
| `openstack flavor vertical create <nome> --vcpus-min N --vcpus-max M --ram MB [--disk GB] [--ephemeral GB] [--swap MB] [--placement current\|max] [--public\|--private] [--project P ...] [--id ID]` | cria um flavor vertical em um passo |
| `openstack flavor vertical list [--long]` | lista os flavors verticais (públicos e privados) |
| `openstack flavor vertical show <flavor>` | limites de vCPU e estratégia de um flavor |
| `openstack flavor vertical set <flavor> [--vcpus-max M] [--placement current\|max \| --default-placement]` | muda o teto ou a estratégia (vira vertical se era estático) |

Exemplos:

```sh
openstack flavor vertical create m1.vertical --vcpus-min 2 --vcpus-max 8 --ram 2048 --disk 10
openstack server create --flavor m1.vertical --image ubuntu-24.04-noble --network shared --key-name rms vm1
openstack server vcpus set vm1 6 --wait
openstack server vcpus show vm1 -f value -c vcpus_current     # 6
openstack server vcpus list --all-projects --vertical
openstack flavor vertical set m1.vertical --vcpus-max 12 --placement max
```

- Erros da API aparecem com o código e a mensagem do Nova, por exemplo
  `HTTP 400: Requested 9 vCPUs is outside the allowed range [2, 8] ...` ou
  `HTTP 409: ... no VCPU capacity ...`.
- `server vcpus set --wait` termina com código 1 se a mudança falhar e
  indica o `request-id` para `openstack server event show`.
- `flavor vertical create` apaga o flavor se não conseguir gravar os extra
  specs ou o acesso dos projetos, para não deixar um flavor "meio vertical".
- `flavor vertical set` não altera servidores existentes: o Nova guarda uma
  cópia do flavor em cada servidor.
- O plugin usa a sessão do openstacksdk do próprio `openstack` e chama a API
  com a microversão 2.105; não há dependência nova no servidor.

### 3.3 Comandos do `openstack` que passam a valer

```sh
# flavor vertical: 2 vCPUs no boot, até 8 ao vivo
openstack flavor create --vcpus 2 --ram 2048 --disk 10 m1.vertical
openstack flavor set --property hw:vcpus_max=8 m1.vertical
openstack flavor set --property hw:vcpus_placement=max m1.vertical   # opcional

# imagem que só suporta até 4 vCPUs (ou sem hotplug: igual ao vcpus do flavor)
openstack image set --property hw_vcpus_max=4 minha-imagem

# auditoria
openstack server event list SERVIDOR          # ações set_vcpus
openstack server event show SERVIDOR REQ_ID

# trait do compute
openstack resource provider trait list RP_UUID | grep CUSTOM_VCPU_HOTPLUG
# alocação da instância
openstack resource provider allocation show SERVIDOR
```

`openstack flavor set` recusa (HTTP 400) combinações inválidas, por exemplo
`hw:vcpus_max` menor ou igual ao `vcpus`, ou junto com `hw:cpu_policy=dedicated`.

---

### 3.4 Autocare: o Nova escalona sozinho (sleepcycle)

O nova-compute pode aplicar sozinho as decisões do **sleepcycle**, que mede
cada VM do host por eBPF e decide UP/DOWN/HOLD a cada segundo. Basta a VM ter
flavor vertical e o metadata `autocare=true`:

```sh
openstack server set --property autocare=true <server>
openstack nova sleepcycle tui attach      # ver o sleepcycle trabalhando (sair: Ctrl-b d)
```

O sleepcycle roda sem modificações (`sleepcycle-scale.service`, dentro de um
tmux, servindo `/actions` e `/metrics`); o `nova/compute/autocare.py` lê as
decisões e as aplica pela API do Nova (`setVcpus`, com quota, Placement,
instance action e notificações). Métricas no Prometheus (sleepcycle `:9101`,
`:9102`; Autocare `:9103`) e logs do sleepcycle em `/var/log/sleepcycle/`.
Instalação, opções e operação: [`tools/sleepcycle/README.md`](tools/sleepcycle/README.md).

## 4. Preparar as imagens (guest)

O hypervisor pluga a vCPU, mas o **guest precisa pô-la online**. O Ubuntu
sobre KVM deixa a vCPU offline; use uma regra de udev na imagem ou via
cloud-init:

```yaml
#cloud-config
write_files:
  - path: /etc/udev/rules.d/99-cpu-hotplug.rules
    content: |
      SUBSYSTEM=="cpu", ACTION=="add", TEST=="online", ATTR{online}=="0", ATTR{online}="1"
runcmd:
  - [udevadm, control, --reload-rules]
```

Verificação dentro da VM: `nproc` e `cat /sys/devices/system/cpu/online`.

## 5. Atualização (upgrade)

A RPC nova exige compute RPC 6.6 (versão de serviço 75). Atualize todos os
computes antes de liberar a microversão 2.105; computes antigos recusam a ação.

## 6. Limitações e pendências

- Memória elástica (virtio-mem, fase 2 do guia) não foi implementada.
- Pinning, realtime e guests com mais de um nó NUMA são recusados.
- As métricas para Prometheus (seções 10.1 e 10.2 do guia) dependem de
  exporters fora deste repositório.
- Os comandos `openstack server vcpus` / `openstack flavor vertical` vêm do
  plugin deste repositório; o `python-openstackclient` upstream não os tem.
