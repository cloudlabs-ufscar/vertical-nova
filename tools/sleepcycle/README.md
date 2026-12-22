# sleepcycle + nova Autocare

Integração do [sleepcycle](https://github.com/msrenan/vertical-scaler)
(medição de ociosidade de vCPUs por eBPF e decisão de escalonamento vertical)
com o nova-compute, para que o Nova **monitore e escalone sozinho** as VMs
com **Autocare** ligado.

O sleepcycle **não é modificado**: é compilado a partir do repositório
original e roda com os seus próprios comandos e opções. Do lado do Nova há
só a cola (`nova/compute/autocare.py`) e o necessário para implantar e
operar (este diretório e o comando `openstack nova sleepcycle tui attach`).

## Como funciona

```
nó de compute
 ├─ sleepcycle-scale.service
 │    tmux (sessão "sleepcycle", /run/sleepcycle/tui.sock)
 │      └─ sleepcycle scale --listen 127.0.0.1:9102 --log <fifo> --csv <fifo>
 │           mede todas as VMs (eBPF) e decide UP/DOWN/HOLD a cada segundo
 │           GET /actions  último UP/DOWN de cada VM   → nova-compute
 │           GET /metrics  decisões e estatísticas    → Prometheus
 │           TUI           visão ao vivo              → openstack nova sleepcycle tui attach
 │           log e CSV     /var/log/sleepcycle/scale.{log,csv} (append, logrotate)
 ├─ sleepcycle-export.service (unidade do próprio repositório)
 │      GET /metrics em 127.0.0.1:9101: idle/wait/run por vCPU → Prometheus
 └─ nova-compute, [autocare] enabled = True
        lê /actions; para cada UP/DOWN novo de uma instância deste host com
        metadata autocare=true e flavor vertical (hw:vcpus_max), chama
        POST /servers/{id}/action {"setVcpus": {"vcpus": N}} (microversão
        2.105) com as credenciais do grupo [autocare]
        → política, quota de cores, claim no Placement, instance action
          set_vcpus, notificações: o mesmo caminho de um usuário
        GET /metrics em 127.0.0.1:9103: aplicadas, recusadas, ignoradas
```

- **Quem decide** é só o sleepcycle (regra estatística, persistência,
  cooldown, limites de hotplug e de vCPUs do boot). **Quem aplica** é o Nova.
  O `auto-scaler/` do sleepcycle, que aplica direto no libvirt, **não é
  usado**: ele mudaria as vCPUs por fora do Nova (banco, quota e Placement
  ficariam inconsistentes).
- O sleepcycle observa **todas** as VMs do nó (a TUI e as métricas mostram
  todas); o Nova só aplica nas que têm Autocare.
- Cada decisão é aplicada no máximo uma vez (pelo `id` da ação; os ids
  recomeçam quando o sleepcycle reinicia). Decisões com mais de
  `[autocare] max_action_age` (5 s) não são aplicadas.
- Se o Nova recusar (sem capacidade no host, quota, tarefa em andamento),
  a recusa vai para o log do nova-compute e para as métricas; o sleepcycle
  decide de novo depois.
- O log do sleepcycle é aberto por ele com `fopen("w")` (truncaria a cada
  reinício). Por isso ele escreve em FIFOs, e o `nova-scale` acrescenta as
  linhas aos arquivos: o histórico sobrevive a reinícios e o logrotate
  (`copytruncate`) é seguro.

## Ligar o Autocare numa VM

A VM precisa de um flavor vertical (`hw:vcpus_max`) e do metadata
`autocare=true`:

```sh
openstack server set --property autocare=true <server>      # liga
openstack server unset --property autocare <server>         # desliga
openstack server create ... --property autocare=true ...    # já na criação
openstack server vcpus list --vertical                      # coluna Autocare
```

O guest precisa pôr as vCPUs novas online (regra de udev, ver
`VERTICAL-SCALING.md`).

## Instalação num nó de compute

```sh
# cópia do repositório do sleepcycle (o HEAD commitado, sem alterá-lo)
git -C ~/vertical-scaler archive HEAD | ssh compute 'sudo mkdir -p /opt/sleepcycle/src && sudo tar -x -C /opt/sleepcycle/src'

# no nó (root):
/opt/stack/nova/tools/sleepcycle/install.sh --source /opt/sleepcycle/src --monitoring
```

O `install.sh`:

1. instala `clang`, `libbpf-dev`, `libelf-dev`, `tmux` (se faltarem),
   compila o sleepcycle (`make`, `SVM=1` em AMD) e o instala em
   `/usr/local/bin/sleepcycle`;
2. instala `sleepcycle-scale.service` (+ `/usr/local/libexec/sleepcycle/nova-scale`,
   `/etc/default/sleepcycle-nova`, `/etc/logrotate.d/sleepcycle`);
3. instala `sleepcycle-export.service` do próprio repositório;
4. com `--monitoring`, sobe em Docker um **Prometheus** (`:9090`) e um
   **Grafana** (`:3030`) do OpenStack, separados de outros (por exemplo os do
   Ceph), com os dashboards do sleepcycle (`sleepcycle`, `sleepcycle scale`)
   e o `nova Autocare`. A senha do `admin` do Grafana fica em
   `/etc/openstack-monitoring/grafana-admin-password`.

Depois, no `nova-cpu.conf` do nó (no DevStack, também no `local.conf`, em
`[[post-config|$NOVA_CPU_CONF]]`):

```ini
[autocare]
enabled = True
sleepcycle_url = http://127.0.0.1:9102
auth_type = password
auth_url = http://<keystone>/identity
username = nova
password = <senha do usuário de serviço nova>
user_domain_name = Default
project_name = service
project_domain_name = Default
```

e reinicie o nova-compute.

### Opções (`[autocare]`)

| Opção | Padrão | Efeito |
|---|---|---|
| `enabled` | `False` | aplica as decisões do sleepcycle |
| `sleepcycle_url` | `http://127.0.0.1:9102` | API do `sleepcycle scale --listen` |
| `poll_interval` | `1.0` | segundos entre leituras de `/actions` |
| `max_action_age` | `5.0` | decisões mais velhas não são aplicadas |
| `metadata_key` | `autocare` | chave de metadata que liga o Autocare |
| `instance_refresh_interval` | `10` | releitura das instâncias do host |
| `metrics_listen` | `127.0.0.1:9103` | métricas do Autocare (vazio desliga) |
| `auth_*`, `username`, ... | | credenciais keystone para a API do Nova |

As opções do próprio sleepcycle (limiares, persistência, cooldown, janela
longa...) vão em `SLEEPCYCLE_SCALE_OPTS` em `/etc/default/sleepcycle-nova`,
seguidas de `systemctl restart sleepcycle-scale`.

## Operação

| Para | Comando |
|---|---|
| ver o sleepcycle trabalhando (TUI, só leitura) | `openstack nova sleepcycle tui attach` (sair: `Ctrl-b d`) |
| TUI de outro nó | `openstack nova sleepcycle tui attach --host <nó>` |
| TUI com teclas (`v` + VM, `p`) | `openstack nova sleepcycle tui attach --interactive` (root) |
| estado do serviço | `systemctl status sleepcycle-scale sleepcycle-export` |
| log do sleepcycle | `tail -f /var/log/sleepcycle/scale.log` |
| CSV do sleepcycle | `/var/log/sleepcycle/scale.csv` |
| mensagens do sleepcycle | `/var/log/sleepcycle/scale.stderr.log` |
| o que o Nova aplicou | `journalctl -u devstack@n-cpu \| grep Autocare` |
| auditoria por VM | `openstack server event list <server>` (ações `set_vcpus` do usuário `nova`) |
| decisões ao vivo | `curl -s 127.0.0.1:9102/actions`, `curl -s 127.0.0.1:9102/data` |
| métricas | `curl -s 127.0.0.1:9102/metrics` (scale), `:9101` (export), `:9103` (Autocare) |

Na TUI, `q` encerra o sleepcycle; o serviço o reinicia em 5 s (o modo
padrão, só leitura, não deixa as teclas chegarem a ele).

### Métricas do Autocare (`:9103`)

| Métrica | Tipo | Rótulos | Conteúdo |
|---|---|---|---|
| `nova_autocare_sleepcycle_up` | gauge | | 1 se a última leitura de `/actions` funcionou |
| `nova_autocare_sleepcycle_run_start_seconds` | gauge | | início da execução atual do sleepcycle |
| `nova_autocare_polls_total`, `..._poll_errors_total` | counter | | leituras de `/actions` e falhas |
| `nova_autocare_instance_enabled` | gauge | `vm_name`, `vm_uuid` | instâncias do host: 1 Autocare ligado, 0 desligado |
| `nova_autocare_actions_total` | counter | `vm_name`, `vm_uuid`, `decision`, `result` | decisões tratadas: `applied`, `refused` (quota/capacidade), `busy`, `stale`, `autocare_off`, `not_vertical`, `out_of_sync`, `invalid`, `error` |
| `nova_autocare_last_applied_timestamp_seconds` | gauge | `vm_name`, `vm_uuid` | quando a última decisão foi aplicada |

`vm_name` é o nome do domínio libvirt (`instance-0000000x`), o mesmo rótulo
das métricas do sleepcycle, então as séries se juntam.
