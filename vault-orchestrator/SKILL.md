---
name: vault-orchestrator
description: 用户输入 /vault、要求编译知识库，或在 Obsidian 中编译剪藏、归档会话、合并主题、同步索引、检索已有笔记或检查知识库健康时使用。
version: 2.1.3
---

# Vault Orchestrator

按来源证据增量维护 Obsidian 知识库：先查已有主题，把材料整理成可复用的结论，核对写入结果后再同步检索。安装本技能不会启动推理服务、不会批量上传笔记、不会改动计划任务。本说明不含任何机器相关路径，位置一律由环境变量或显式参数给出，不依赖当前工作目录；未给出时按「变量与路径」的规则报错，不猜。

本说明内部的代码围栏一律用三个波浪号，宿主文档用三个反引号包住整篇时不会提前闭合。

## 何时使用

- 「/vault」「编译知识库」「归档本会话」「把剪藏整理进 Wiki」：执行「工作流程」的九步。每日例程只处理当轮新增和变化的来源；由外部调度触发时同样走这九步，本技能不改计划任务。
- 「根据我的笔记」「查一下以前的结论」：只读查询，从根索引到领域索引、正文、双链和原始出处，给出文件与证据位置。检索优先用 Obsidian 官方 CLI 或 mcp-obsidian 的检索/读取工具，其次才是本库语义索引；不要用图形界面（截图、鼠标键盘）代替检索。
- 「以前说过什么」「按上次的口径」：默认走 MemorySQL。先 memorysql__search（kind=memory）召回，必要时 memorysql__get_context 确认落点。MemorySQL 是跨会话共享记忆层，不是知识库正文本体：命中只当线索，引用前回读库内真实页面；原文、逐字稿、剪藏全文和大附件不进记忆层。旧 EverOS 只作历史存档，默认不启用。
- 「同步知识库」：先核对端点与方向。整库精简、升级、跨设备迁移、备份与回滚的规则写在本说明的「维护动作」一节，不依赖外部手册。
- 不适用：普通文件整理、单独制作办公文档、外部搜索。这些不需要运行库级编译。

## 技能治理（Magpie 统一管理）

本技能的维护源为 GitHub 仓库 `hawchou1995/vault-orchestrator` 下的 `vault-orchestrator` 目录。先在独立 Git 工作树改动并测试，提交后推送到 main，再通过 Magpie 资源库按技能名更新。核实来源、提交号和已分发的版本，保留旧提交以便回退。仓库不包含本机私有配置。

本技能与其他依赖技能一律只经 Magpie 资源库 → 技能完成登记、安装、分发、源更新、同步与回滚；不要手工把文件拷进客户端技能目录，也不要编辑 Magpie 自己的库文件。

- 本地 folder 源：把**含 SKILL.md 的生成子目录**（`vault-orchestrator`）登记为 folder 源，不要选它的父目录；来源要持久，不放在会被清理的临时目录，也不要随手删除。folder 源单独维护；`link` 方式在已选宿主上自动生效，`copy` 方式用 Magpie 同步并先确认影响范围。更新时先改独立源（版本号递增），再在 Magpie 核对已选目标与分发结果，最后让宿主重载。
- 市场远程来源：版本与内容由发布者维护，本机只选择与升级，不改远程源；与 folder 源的差异在来源权威、更新方式（发布者推送 vs 本地改源）和离线可用性。GitHub 来源按名更新：`magpie library skill update <name>`。
- 校验：`magpie library` 看每个宿主实际拿到什么；`magpie library skill agents <skill> <agents>` 只做「已登记技能分配给哪些宿主」，不是安装动作。分发前后各看一次。
- 边界：不发布、不删除、不做全局同步；技能的安装、更新、分发只经 Magpie，不用 `npx` 或其他平台直装命令。发布、删除与整库同步属破坏性动作，须用户明确要求才做。

## 变量与路径

本机私有配置只有两处：一个**独立配置目录**里的 env.local.sh（存本机绝对路径，制备工具在显式 `--config-dir` 时生成，不进源包、不进清单）与 activate.sh（加载器，同目录）。配置目录与本技能源、`KIT_DIR`、知识库互不重叠，也不假定它在技能源目录里。加载入口统一用环境变量 `VO_SKILL_DIR` 指向这个配置目录，不写任何目录字面量：

- 首次使用：先把 `VO_SKILL_DIR` 指到该配置目录，再 `source "$VO_SKILL_DIR/activate.sh"`；加载器会重算并固化这个目录，命令不猜目录、不依赖当前工作目录。
- 会话重开再 source 一次即可；命令头发现 VAULT_ROOT 已就位就不再重复加载。
- env.local.sh 缺失时 activate.sh 仍把 VO_SKILL_DIR 指向配置目录并在命令头报缺失，不静默继续。
- 加载器与被加载文件都只读，不启动服务、不改计划任务、不改库。


| 变量 | 用途 | 缺失时 |
|---|---|---|
| VO_SKILL_DIR | 本机私有配置目录（独立于技能源与 KIT），仅用于定位 env.local.sh | 不加载 env.local.sh；其余变量必须已显式设置 |
| KIT_DIR | 工具目录：一层平铺，含 vault_embed.py、pi_sync.py 与全部运维脚本 | 与 SKILL_SCRIPTS 二者必须有其一 |
| SKILL_SCRIPTS | 旧安装的脚本目录（技能目录下的 scripts） | 由 KIT_DIR 顶替 |
| PYTHON_BIN | 跑编译、写盘、巡检、索引的解释器 | 依次找 python3、python |
| ECC_PYTHON | 每日例程专用解释器（与 PYTHON_BIN 不同） | 不自动发现；例程脚本显式传入 |
| VAULT_ROOT | Obsidian 库根目录 | 报错退出，不取当前工作目录 |
| VAULT_DB | 语义索引数据库文件 | 索引步骤报错退出，不以默认库代替 |
| VAULT_SYNC_HOME | 队列与锁的独立根目录 | 由同步器自行决定（用户级缓存） |
| VAULT_EMBED_PY | vault_embed.py 的路径 | 依次找 PATH、工具目录、VAULT_EMBED_DIR |
| VAULT_EMBED_DIR | vault_embed.py 所在目录（同步器导入用） | 取 VAULT_EMBED_PY 的父目录 |
| VAULT_EMBED_URL | 嵌入服务端点 | 默认 http://127.0.0.1:8765/v1/embeddings |
| BACKUP_ROOT | 改动前备份的根目录 | 报错退出；写前必须能落备份 |
| MEMORYSQL_PLUGIN_ROOT | MemorySQL 插件根目录 | 不自动发现；排障时显式传入 |
| MEMORYSQL_DB | MemorySQL 数据库文件 | 不自动发现；排障时显式传入 |
| MAGPIE_MEMORY_DIR | magpie 原生记忆目录（只读存档） | 不自动发现；追溯时显式传入 |
| EVEROS_ROOT | 旧 EverOS 数据目录（只读存档） | 不自动发现；仅历史核对时使用 |

任务级变量（每次任务由用户或调度给出，不写进 env.local.sh）：SOURCE 是导出或导入的来源目录；DOMAIN 是目标领域目录名，形如 NN-Name-Slug；SUBDIR 是域内子目录名；QUERY 是本次检索的主题词；SCOPE 是库内相对子目录，留空表示整库；APP_ID 与 PROJECT_ID 是历史知识层命名空间；EVEROS_URL 与 EVEROS_OUT_DIR 只在历史核对时使用。执行对应命令前先赋值，缺值时不要执行该条命令。

目录解析：新安装看 KIT_DIR（一层平铺 vault_embed.py、pi_sync.py 与运维脚本）；旧安装看 SKILL_SCRIPTS（技能目录下的 scripts，vault_embed.py 可能在别处，用 VAULT_EMBED_DIR 指过去）。两者都没有时命令头直接报错，不猜目录层级。队列入口先看工具目录有没有 pi_sync.py，有就用它，没有就用 vault_index_sync.py。

## 解释器与服务

- PYTHON_BIN 与 ECC_PYTHON 是两个真实不同的环境：PYTHON_BIN 必须能导入 sqlite-vec 与 requests，用于门禁、写盘、巡检与索引；ECC_PYTHON 只跑每日例程侧脚本，缺 sqlite-vec 是正常的。两者不可互换，混用会得到「ModuleNotFoundError: sqlite_vec」或版本不一致的报错。
- 8765 只承担语义索引（嵌入与查询）。门禁、写盘、导出、图谱巡检、分域体检、CLI/MCP 检索都不依赖它，可以独立使用；8766 是重排服务，可缺省，缺了只降重排质量。
- 索引不可用时：索引相关命令报错并留队，其余步骤照常完成并在交付里注明「索引待补」。不要因为 8765 不可用就停下整个编译，也不要静默跳过索引。

有独立 KIT 时先加载 activate.sh。直接使用 Git 分发包时，将 SKILL_SCRIPTS 设为本文件同级的 scripts 绝对路径。两种方式都须确认 VAULT_ROOT 和 VAULT_DB 指向同一套库。

命令头（后续各步在同一会话执行，变量缺一即停）

~~~bash
# 配置已由 activate.sh 注入时跳过；否则仅在 VO_SKILL_DIR 已知时兜底加载
if [ -z "${VAULT_ROOT:-}" ] && [ -n "${VO_SKILL_DIR:-}" ] && [ -r "$VO_SKILL_DIR/env.local.sh" ]; then . "$VO_SKILL_DIR/env.local.sh"; fi
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
PY="${PYTHON_BIN:-$(command -v python3 || command -v python)}"
VAULT="${VAULT_ROOT:-}"
if [ -z "$VAULT" ]; then echo "未加载配置：先 source \"$VO_SKILL_DIR/activate.sh\"（VO_SKILL_DIR 指向含加载器的私有配置目录），或显式设置 VAULT_ROOT；本技能不依赖当前工作目录" >&2; exit 1; fi
if [ ! -d "$VAULT" ]; then echo "VAULT_ROOT 不是有效目录：$VAULT" >&2; exit 1; fi
if [ -n "${KIT_DIR:-}" ] && [ -f "$KIT_DIR/vault_compile_gate.py" ]; then S="$KIT_DIR"
elif [ -n "${SKILL_SCRIPTS:-}" ] && [ -f "$SKILL_SCRIPTS/vault_compile_gate.py" ]; then S="$SKILL_SCRIPTS"
else echo "需要显式设置 KIT_DIR（新安装）或 SKILL_SCRIPTS（旧安装）指向含运维脚本的目录" >&2; exit 1; fi
if [ -n "${VAULT_EMBED_PY:-}" ]; then VE="$VAULT_EMBED_PY"
elif command -v vault_embed.py >/dev/null 2>&1; then VE="$(command -v vault_embed.py)"
elif [ -f "$S/vault_embed.py" ]; then VE="$S/vault_embed.py"
elif [ -n "${VAULT_EMBED_DIR:-}" ] && [ -f "$VAULT_EMBED_DIR/vault_embed.py" ]; then VE="$VAULT_EMBED_DIR/vault_embed.py"
else VE="$S/vault_embed.py"; fi
export VAULT_EMBED_DIR="${VAULT_EMBED_DIR:-$(dirname "$VE")}"
if [ -f "$S/pi_sync.py" ]; then Q="$S/pi_sync.py"; else Q="$S/vault_index_sync.py"; fi
~~~

## 工作流程

以下命令在同一 shell 会话中执行，先跑命令头。用户本次范围、库内 AGENTS.md、领域规范与当日调度优先于本说明。九个步骤对应部署指南第 7 节的编译流程；本技能只描述怎么执行，不重复安装步骤。

1. 确定来源和范围。读取根 AGENTS.md、INDEX.md、适用的领域规范和来源清单 .manifest.json。只处理指定来源。00-Inbox 只取 ready 草稿。00-raw 的剪藏按内容核对 99-Archive 和 log.md，附件、状态说明和回流副本不重复编译。外部来源记录 URL、作者、时间、版本或素材 ID。归档问答时区分明确授权与尚待确认的提议。

2. 识别增量。比对来源标识与内容哈希。首次入库、正文变化、元数据变化分开列出，未变化的源不写。旧哈希保留到写入验证完成。日期和文件名只用于初筛，不作为增量依据。

3. 判重和归类。查根索引、领域索引、标题、关键句及出处，必要时语义召回后读原笔记。跨会话结论先用 memorysql__search（必须带 kind=memory，否则会命中会话原文与消息）召回作线索，证据仍以库内正文为准。已有主题在原页增量修改，不按日期重复建页。core 合并有效证据，supporting 有新主张时更新，peripheral 只在直接相关时处理。没有新增结论就不写。

4. 整理候选稿。每批一个主题，按领域前缀命名，保留原文引用和证据位置。区分事实、推断 ^[inferred]、冲突 ^[ambiguous]，未核项标 pending-verify。保留可追溯的来源、关联和反例；原始逐字稿与大附件独立存放。常规主题页下列八键必检：domain、type、tags、related-domains、pending-verify、ima-media-id、created、updated。索引页、模板页、项目页按各自结构验证。

5. 检查与预演。在会话临时目录准备完整候选稿。CANDIDATE 是候选文件路径，REL 是库内目标相对路径，禁止越界或经过指向库外的链接。检查正文里的本机绝对路径、疑似密钥、无效链接和缺失元数据。先看预演差异，再写入。

~~~bash
"$PY" "$S/vault_compile_gate.py" "$CANDIDATE" --vault "$VAULT" --require-keys domain,type,tags,related-domains,pending-verify,ima-media-id,created,updated --strict
"$PY" "$S/obsidian_writer.py" --vault "$VAULT" --file "$REL" --content-file "$CANDIDATE" --dry-run --json
~~~

6. 落盘和回读。修改旧页前先备份到 BACKUP_ROOT 下的独立目录，并重新校验原稿哈希。局部更新优先用编辑工具。新页可执行下列命令。发生冲突先重读和合并，只在明确覆盖已核对的目标时使用 --force。写后核对正文、哈希、图片和链接。批量导出只用于明确选定的材料：下列导出命令缺省只预演，核对来源标记与目标路径后再给同一条命令加 --apply 落盘。

~~~bash
"$PY" "$S/obsidian_writer.py" --vault "$VAULT" --file "$REL" --content-file "$CANDIDATE" --apply --json
"$PY" "$S/export_docs_to_vault.py" --source "$SOURCE" --target-domain "$DOMAIN" --out-subdir "$SUBDIR" --vault "$VAULT" --json
~~~

7. 同步三处目录和审计。三处指：正文、根 INDEX.md、追加式 log.md。每批编译后同时核对这三处，再更新领域索引、统计和成功源的清单记录。失败留队：失败源连同源标识、哈希、错误和重试次数写进清单的 pending 段，成功后清除该条；下次只重试 pending 段，不重复处理已成功的源。保留历史引用，修正活引用，不改无关段落（已有页只改相关块，不重排整页）。项目长期记忆单列，读 16-项目长期记忆-Projects 下的项目索引，按模板收录决策、复现与修复、口径与接口、对外承诺；已有页只改相关块，同日合一行，更新 last-update 与 pending-verify；新页才改成员表、根 INDEX.md 分区入口和 log.md。周一执行日合并重复、失效结论划线归历史、超过 14 天未动的待办标 ⏳stale、超过 400 行的档案折叠 90 天前时间线。跨会话要沿用的口径与决策另用 memorysql__write 沉淀，规则见「记忆层」。

8. 验证图谱和索引。图谱与分域巡检只读、不依赖 8765，先跑；语义索引单独跑，失败只影响索引。索引预演如有孤儿，先列清单等确认，不要直接运行会自动清理的原生索引。队列入口支持 mark、touch、sync、status；多库或临时验收时用 VAULT_SYNC_HOME 指向独立根目录，避免触碰生产队列。索引失败时把待补路径留给队列，交付里注明「索引待补」，不重试风暴。全库增量只报孤儿数。查询用真实主题词，并回读命中正文。

~~~bash
"$PY" "$S/knowledge_graph_check.py" --vault "$VAULT" --top 5 --json
"$PY" "$S/domain_health_eval.py" --vault "$VAULT" --json
DB="${VAULT_DB:-}"; [ -n "$DB" ] || { echo "索引步骤必须显式设置 VAULT_DB" >&2; exit 1; }
"$PY" "$VE" index --dry-run --vault "$VAULT" --db "$DB"
"$PY" "$Q" mark --vault "$VAULT" "$REL"
"$PY" "$Q" sync --vault "$VAULT" --budget 45
VAULT_ROOT="$VAULT" "$PY" "$Q" status
"$PY" "$VE" query "$QUERY" --top 5 --db "$DB"
~~~

9. 复核交付。确认新建、更新、跳过、冲突、待核数量与审计记录一致。有新领域或触发词时，按库内约定更新入口，避免同义副本。未核实的外部结果单列。禁止只凭一个退出码宣称同步成功。索引待补、记忆写入失败都要单独列出。记忆沉淀另验：同关键词 memorysql__search（kind=memory）回读且内容一致、memorysql__get_context 落点正确才算成功。结论被推翻时写新条并在正文标注「取代 <旧条摘要>」，旧条留档不删。MemorySQL 不可用或写入失败时如实报不可用并停止：不回落 EverOS，不回落 magpie 原生记忆，不启动旧服务，不改用别的记忆库。

## 记忆层（MemorySQL，默认）

MemorySQL 由 MCP 提供，工具名前缀随客户端而定，以实际可用名为准：search 召回、write 沉淀、get_context 确认身份与落点、log_progress 收工交接。排障时用 MEMORYSQL_PLUGIN_ROOT、MEMORYSQL_DB 定位插件与数据库；MAGPIE_MEMORY_DIR 只作只读存档。

- 回忆：动手前先 search（kind=memory）。命中只当线索，引用前回读库内真实页面；当前用户指令优先于记忆。
- 沉淀：用户明确要求记住，或形成稳定口径、决策、项目约定时 write。kind 限 fact、preference、persona、decision；content 必填。跨 Agent 条目省略 agent 字段（传了会绑成单 Agent 专属）。没有 why 字段，依据写进正文末尾。一条一事、声明式，写结论加库内可追溯位置。
- 边界：原文、逐字稿、剪藏全文与附件不上传。记忆层不是知识库正文本体。
- 验证：写入后同关键词 search（kind=memory）回读，内容一致且 get_context 落点正确才算成功。
- 失效：结论变化或被推翻时写新条，并在正文标注「取代 <旧条摘要>」，旧条留档。MemorySQL 没有 forget 或 delete 工具，禁止自动删除；取代关系必须显式可查，不留两条互不关联的矛盾记忆。
- 故障：不可用或写入失败时如实报不可用并停止。不自动回落 EverOS，不回落到 magpie 原生记忆，不启动旧服务，不擅自换用其他记忆库。

## 历史迁移（只读核对，默认不启用）

旧记忆层已迁到 MemorySQL，旧服务的导入与检索不在主流程里。仅在明确要求复现旧流程、或核对历史数据时启用，且不因 MemorySQL 失效而回落。只读核对用存档里的 lookup.py 离线读 manifest 与 memcell 快照（--verify、--query、--id --show），数据根由 EVEROS_ROOT 给出；不启动服务、不写库。

确需重放旧导入时，先预检旧服务 /health，确认 app_id、project_id、服务端点与授权文档范围；端点由 EVEROS_URL 给出，台账目录由 EVEROS_OUT_DIR 给出。先取一篇验证。导入实际会上传文件，不是写入预演；只读查询只跑检索那条。这两条命令只在历史核对时使用，主流程不引用。

~~~bash
"$PY" "$S/import_markdown_to_knowledge.py" --no-server --vault "$VAULT" --scope "$SCOPE" --limit 1 --app-id "$APP_ID" --project-id "$PROJECT_ID" --out-dir "$EVEROS_OUT_DIR"
"$PY" "$S/query_knowledge.py" --no-server --app-id "$APP_ID" --project-id "$PROJECT_ID" --query "$QUERY" --out-dir "$EVEROS_OUT_DIR"
~~~

## 维护动作（精简、升级、迁移、备份）

这些规则直接写在技能里，不需要另找手册。

- 备份：任何批量改动前，把受影响页面复制到 BACKUP_ROOT 下的独立批次目录（保留库内相对路径），并记录批次名、时间、文件清单与哈希。回滚 = 还原该批次文件 + 重跑索引。备份不完整就不开始改。
- 精简：先只读体检（图谱 + 分域 + 孤儿清单），列出候选并等确认。确认后按域分批移动，不删除：历史内容移到 99-Archive，log.md 记一行来源与去向；删索引项只在确认页已移走之后。任何"自动清理孤儿"的原生操作都要先预演。
- 升级：升级前备份索引库文件并记录现有条数；升级后重建索引（全量重嵌），比对条数与抽样命中；失败则回滚索引库，不动正文。
- 迁移：整库或整域复制后核对文件数与关键页哈希，重建索引，按主题抽检；跨设备只搬 Markdown 与附件，索引库重建而不是复制。
- 保留期与归档命名沿用库内既有约定；本技能不新增 prune 或自动清理。

~~~bash
BATCH="$BACKUP_ROOT/batch-$(date +%Y%m%d%H%M%S)"
mkdir -p "$BATCH/$(dirname "$REL")" && cp -R "$VAULT/$REL" "$BATCH/$(dirname "$REL")/"
DB="${VAULT_DB:-}"; [ -n "$DB" ] || { echo "重建索引需要显式 VAULT_DB" >&2; exit 1; }
"$PY" "$VE" index --force --vault "$VAULT" --db "$DB"
~~~

## 报错与处理

| 现象 | 判定 | 处理 |
|---|---|---|
| ModuleNotFoundError: sqlite_vec | 解释器用错 | 换回 PYTHON_BIN，不要用 ECC_PYTHON 兜底 |
| 嵌入连接被拒（8765） | 语义索引不可用 | 只跳过索引相关命令，其余步骤继续；待补路径留队并在交付注明 |
| 重排不可用（8766） | 可选服务缺席 | 正常继续，只记一条降级说明 |
| VAULT_ROOT 未设置或不是目录 | 位置缺失 | 立即报错退出；不取当前工作目录，不猜库根 |
| KIT_DIR 与 SKILL_SCRIPTS 都未设 | 找不到运维脚本 | 按安装方式显式设置其一 |
| VAULT_DB 未设置 | 索引步骤缺少目标库 | 立即报错退出，不以默认库代替 |
| 目标页已存在且内容不同 | 写入冲突 | 先重读合并；确需覆盖时用 --force 且已核对目标 |
| 门禁 rc=2 且报缺键 | frontmatter 不完整或候选不合规 | 补键后重跑，不绕过 --strict；rc=1 表示内部错误或文件不存在 |
| 索引预演列出孤儿 | 库与磁盘不一致 | 列清单等确认；不直接运行会自动清理的原生索引 |
| 同步器退出 0 但队列仍非空 | 预算用尽或锁被占用 | status 看 pid 与时长；剩余项留队，下次继续 |
| 队列入口报找不到 vault_embed | VAULT_EMBED_DIR 未指对 | 指向含 vault_embed.py 的目录，或改用 VAULT_EMBED_PY |
| 图谱页数与索引条数不等 | 扫描范围不同 | 属正常；用命中正文与文件核对 |
| MemorySQL 连不上或写入报错 | 记忆层不可用 | 报不可用并停止沉淀；不回落 EverOS 或原生记忆，不启动旧服务 |
| 同一结论出现两条记忆 | 未标注取代关系 | 写新条标注「取代 <旧条摘要>」；不删除旧条 |

## 验收

先做静态与安装验收，再做功能验收。任何一项没跑就不算通过。

1. 技能安装与清单：用部署指南第 7 节的安装程序 --check 校验本文件结构与禁项（含围栏检查：技能内不得出现三反引号围栏）；用来源映射校验程序对 GUIDE_MD 与清单做块级哈希比对，脚本块必须全绿；文档摘要漂移单独报，不掩盖块级不一致。
2. 门禁：有效候选 rc=0；无效候选或缺键在 --strict 下 rc=2；rc=1 只作内部错误/文件缺失处理。
3. 写盘：dry-run 不产生文件；apply 后正文与哈希一致；同内容重复写入幂等；内容不同的覆盖被拒。
4. 图谱与分域：两个巡检实跑出 JSON，8765 停机时同样通过。
5. 队列：mark 后 status 显示队列条数；sync 后 pending 减少或清零；锁存在时同步退出 0 且不报错。两种布局各验一次：KIT_DIR 平铺（用 pi_sync.py）与只给 SKILL_SCRIPTS（用 vault_index_sync.py）。
6. 检索：用真实主题词查询，回读命中文件正文，确认内容一致；能说明走的是 CLI/MCP 或本库索引，不是图形界面。
7. 记忆：search 回读内容一致、get_context 落点正确；被取代的旧条仍在且取代关系清楚；不声称已删除。
8. 备份与回滚：备份批次目录含清单与哈希；回滚演练只还原本批次文件，正文其余内容不变。

## 陷阱

- 位置必须显式。命令里出现具体盘符、家目录拼路径、当前目录兜底或目录层级假设，都会让技能在别的机器上失效或被拒。
- 队列入口两代并存：有 pi_sync.py 就用它（它把队列落到 PI 的 sqlite-vec 后端，旧安装一直这么用），没有则用 vault_index_sync.py。两者都靠 VAULT_EMBED_DIR 找到 vault_embed.py，且都必须显式设置 VAULT_DB；不给 VAULT_DB 时旧适配器可能回落到它自带的默认库。
- 旧适配器源码里的机器常量（默认库根、默认索引库、家目录路径）不得写进文档或移植模板。配置一律用环境变量覆盖；不要为了跑通去改适配器源码。
- 索引不是编译的前置条件。门禁、写盘、导出、图谱、分域、CLI/MCP 检索都能在 8765 停机时独立完成；索引失败要留队并注明，不要因此回滚已完成的正文。
- 导出程序默认写 IMA 来源标签，其他来源需先修正候选元数据。历史导入程序的默认项目与自测词只是示例，实际核对要显式指定项目，并用检索程序查本次素材。主题抽取是异步的，HTTP 200 后要核对 doc_id、topic_count 和命中内容。
- 语义索引、历史记忆层、Markdown 文件三者各自独立。重建技能时不重装模型和常驻服务，不恢复已停用的外部账号或旧同步方式。
- MemorySQL 与库内正文各自独立：原文、逐字稿、剪藏全文和附件不进记忆层；记忆只作线索，引用前回读页面。
- 端口与解释器不要混：索引走 8765 的 CPU 嵌入，8766 只影响重排；日常例程的查询与 no-prune 口径保持不变，本技能不新增 prune 或自动清理。

## 来源清单

随技能附带的 references/guide-sources.json 记录部署指南的版本、文档摘要与每个内联程序的章节和块哈希。块哈希规则：代码块按行拼接后补一个换行，再算 SHA-256。清单同时识别两种键：旧版 scripts（按名字索引，其章节号 7.3、7.4、11.4–11.9 只用于解析旧版文档，主流程不引用）与新版 files（按内联文件名索引）。两者可并存，但新文档一律以 files 为准。

内联文件的标记规则（严格）：标记必须独占一行、只含该注释本身，紧接其后就是围栏；同一文件名只能出现一次；块内容不能为空。正文里要提到这种标记时，写进行内代码或带前缀的句子，不要让它独占一行，否则会被当成文件。
