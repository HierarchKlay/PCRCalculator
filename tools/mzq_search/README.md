# MZQ 摸轴实验基座 0.6

输入一个 PCRCalculator 战斗请求，Python 程序通过发行版 .NET 服务的 `/simulate` 生成并评价候选。需要 Python 3.10 或更新版本，仅使用标准库。在本目录执行命令。Unity 编辑器与 LLM 均为可选。

## 从选队到确认成轴

0.6 增加六个可按需运行的标准库模块。它们沿用既有请求和回放；原有四种搜索命令及默认预算不变。以下命令从本目录运行，替换示例路径、角色 ID 和帧号即可。每个模块均提供 `--help`。

| 遇到的问题 | 工具与结果 |
|---|---|
| 全 SET 白字初筛容易淘汰开局有救的队 | `roster_screen` 读固定种子的初筛 CSV；保留每个属性或职责分组的高分队、指定保护队和可选抽样，再按总榜用完剩余名额。输出每队晋级原因、全榜/组内排名、实际终帧和覆盖数。 |
| 一个主 C 多打了一发，全刀是否获益 | `cycle_tradeoff compare` 对同一张首蓝宽表按战斗和结算种子成对相减，选读逐人终盘 TP/UB、逐段白字诊断。`factorial` 比较原/新练度 × 原/新时序在每个配对上的边际收益和交互。 |
| 少溢出的 TP 是否让谁提早跨满 | `tp_budget` 从两个原生回放按普通玩家 ID 和共同截止帧，或从两条代表局导出，比较实收、跨满、实放和末 TP。输出只使用源记录中有的字段。 |
| 要试同一笔增益在王 UB 前后到账 | `event_bracket` 读取已实放的手动请求，按实放到增益到账的延迟反推前后两份请求，保留原有小数顺序。重跑两份请求后用 `snapshot_check` 核对归档中同一来源、动作、目标、金额与王的时间线，列出逐目标扣量差。 |
| 两个按键同分，中间能否给刀手报成连续窗口 | `timing_window` 仅合并逐帧连续、顺序一致、无告警且每个配对损失都不超过阈值的帧。另报空洞、边界和证据中有效的种子数。 |

```sh
python -m mzq_search.roster_screen screen.csv --keep 24 --end-frame 5399 --per-stratum 2 --explore-per-stratum 1
python -m mzq_search.cycle_tradeoff compare scores.csv 原轴 候选轴 --tp terminal.csv --phases windows.csv
python -m mzq_search.cycle_tradeoff factorial build_timing.json
python -m mzq_search.tp_budget replay baseline_result.json candidate_result.json --unit 101 --through-frame 3600
python -m mzq_search.event_bracket frozen.json --unit 101 --ordinal 4 --cast-frame 980 --effect-frame 985 --event-frame 1000 --out probe
python -m mzq_search.snapshot_check paired_excerpt.json --before 早 --after 晚 --boss-ub 2 --source 101 --action 1001 --targets 102 103
python -m mzq_search.timing_window sweep.json --anchor 1200 --max-loss 50000
```

数据入口与复查：

- 阵容 CSV 接受 `unit_ids,stratum,raw_damage,end_frame,battle_seed` 或原生中文初筛表（含种子）。每支队在同一账号、王版本和控制策略下测一次；五个 ID 用斜杠连接并保持站位。通过 `--protect 1/2/3/4/5` 提名有明确救人或改开局假设的队。满时、五人本体存活和首蓝是三个不同字段。
- `cycle_tradeoff` 接受文件路径或 `归档.zip!成员名`。首蓝表首列为“战斗种子”“结算种子”，其余列为具名轴。比对前核实每组抽数、口径和两轴的参赛条件。四格 JSON 的 `cases` 包含“原配置原时序”“只改配置”“只改时序”“配置时序都改”，各自的 `paired` 包含 `[战斗种子, 结算种子, 首蓝, ...]`。代表局个人白字或分段白字不能与跨种子首蓝相加。
- `tp_budget export` 支持代表局按角色的 `tp` 行，也支持用 `--root` 和 `--totals` 指定某人的未截断总收入、总溢出及末 TP 字段。普通回放可能漏记完全溢出的充能及普通扣能，最后一个事件也未必在终场。
- `event_bracket` 的帧按开局后整数帧计，UB 序号从 1 开始。它写出 `before.json`、`after.json` 和标明预期到账帧的 `manifest.json`；不调用模拟服务。后续须用共同设置和种子重跑，确认两笔增益实际夹住同一王事件。`snapshot_check` 的归档数组格式见模块头部，输出只就该对摘录下结论。
- `timing_window` 的标准输入每个测点含 `frame` 和 `runs`，每行写明 `battle, settlement, draws, blue, warnings, actual`；`actual` 中每个位置对应同一角色的同一操作。旧式数组没有种子 ID 时只在有记录支持逐槽配对时传 `--assume-paired-order`。从 ZIP 直接读扫描或扣攻摘录时传 `--member`。没有实测的帧和玩家操作成功率仍待验证。

## 四种输入条件

| 子命令 | 起点 | 搜索范围 | 复核的对照轴 |
|---|---|---|---|
| `improve` | 固定五人和已有轴 | 根据战斗事件移动、增删、重排 UB 和调整一段操作 | 提供的原轴 |
| `construct` | 固定五人 | 清空输入，先通过模拟寻找五人活到结束的起点，再从其实际打出的节奏改轴 | 同五人全员 SET |
| `neighbors` | 五人参考队和账号角色池 | 指定换人半径内的阵容；每个阵容从零构造轴 | 初始可行队全员 SET，参考队满足约束时优先 |
| `pool` | 账号角色池和战斗环境 | 从池中选取五人并构造轴；起始队由搜索种子和角色池确定 | 首支可行队全员 SET |

```powershell
cd tools/mzq_search
python -m mzq_search optimize improve battle.json --budget 240 --out runs/improve
python -m mzq_search optimize construct battle.json --genesis --budget 1000 --width 5 --rounds 8 --moves 32 --out runs/construct
python -m mzq_search optimize neighbors battle.json --pool players.json --swaps 1 --genesis --inner-budget 1000 --budget 3100 --out runs/neighbors
python -m mzq_search optimize pool battle.json --pool players.json --teams 24 --budget 720 --out runs/pool
```

服务默认地址为 `http://127.0.0.1:8080`。可传 `--endpoint` 和 `--engine-label`。输出目录必须是新目录。阵容搜索支持重复传 `--lock 角色ID` 和 `--exclude 角色ID`。角色池是完整 PlayerList 玩家对象的 JSON 数组，每个 unitId 一份代表该账号实际养成的记录。阵容搜索从池中读取装备和星级；初始请求提供 Boss、战斗时长、大师、属性树等公共设置。`pool` 可以只传 Boss 与账号环境，不要求模板包含 PlayerList 或轴。可选 `--cohorts 属性分组.json` 读取角色 ID 分组，在全池均匀覆盖外，留一部分位置试同组五人或四人搭配；`--genesis` 给冷启动增加持续 SET 与单角色延迟开 UB 的候选。

## 搜索一场战斗的过程

1. **先建一条能活的轴。** 冷启动会清除五人的手动帧、SET、序列和事件指令。先用对站位对称的控制方式确认引擎的角色行序，再实测自然小技能循环、AUTO、部分角色持 TP、错开首轮 UB、保护技能或濒死事件附近的修复。全员 SET 仍有一份固定对照。第一轮扩展给生存较好的起点预留位置，同时保留伤害突出的轴。若预算内仍有人提前倒下，报告写入 `unresolved`、首个倒地者和帧，继续从可修复的失败轴搜索。可选 `--preserve-actions` 尝试让被 UB 截断的小技能完成，根据同一角色同一技能的一次完整施放推断延后量。
   初始阵容的普通探索覆盖锁人、排除、换人半径及同属性分层。队伍实测后，用带收缩的加性模型估计角色与两两配合的贡献。提供 `--mechanisms` 时，还会按技能功能组合选队，并根据实战的致死帧、保护覆盖和 TP 事件提出换人。每轮保留普通探索的名额。
2. **读战斗日志。** 在选中的轴上另开一次详细模拟，找首个濒死至阵亡的命中、保护效果起止、技能动作被 UB 打断的位置、TP 满及物魔防变化。在同一技能之前的完整施放中估算生效时间。如果回放显示一项能覆盖致死时刻的减攻技能被 UB 截断，就提出把这次 UB 延到效果落地后。候选再经模拟验证。已有手动轴中、团灭后尚未执行的操作保留，便于救活后续打。
3. **分配模拟次数。** 每个候选先在相同的搜索种子上跑一场。分数用于选优，UB 次数分布和结束时间用于保留不同节奏。入围者使用另一组公共种子重新排名。最终采用整场实际伤害均值作为目标。单次失败、打满率及均值分别记录。 `--teams` 控制队伍数，`--width` 控制晋级名额，`--rounds`、`--moves` 控制改轴深度和每个父轴可提出的候选数；总模拟次数受 `--budget` 限制。
   在 `neighbors` 和 `pool` 可用 `--inner-budget N` 给最多两支队各自保留 N 场从零改轴。前者优先保住原队（原队不可行时用首支可行队）和得分最高的另一队；后者选择外层得分最高的一队与一支阵容有差异的队伍。内层使用不同的训练种子，不做独立复核，返回最佳轴。外层原有最佳轴和内层产生的轴一起进入同一轮确认；最终验证只执行一次。总预算过小时会减少保留的队数，若一支也容不下会提前报告。
4. **在新种子上复核。** 程序先写 `frozen.json`，再比较其与 `baseline.json`。两条轴共享每一对复核种子。 `report.json` 含逐种子伤害、结束帧、胜场数、搜索过的队伍、冻结输入指纹及模拟次数。验证结果不会用于改选。建议并排比较原始均值与配对差；当阵容基准较弱时，较大的涨幅不等价于接近最优。这里只估计采样均值，桌面蓝字需另算。

`--search-seed` 控制队伍抽样、初筛种子及后续种子划分；`--confirm` 和 `--holdout` 分别控制筛选和最终验证的种子数。会提前预留复核预算。详细日志和轻量评估都按实际提交的战斗场数计费。缓存会复用完全相同的请求与种子，运行报告给出实际使用量。新算法可以调用 `optimize()` 并传入同样接口的模拟器；生成算子、资源分配和最终验证分别在独立模块中。

## 固定队从零建轴与已有轴改进

③ `construct` 会给从零打出来的轴预留一次④ `improve` 搜索。在扣除确认和留出后，若发现阶段预算达到 90 场，就分配该阶段约四分之一、至多 600 场给这一步。全程或击破王的回放可转成逐角色实际 UB 帧；只有在同一训练种子上重放，发动帧、结局、结束帧及总伤害都相同，才采用转换。否则继续用原来生成的控制方式。二者都能尝试“只让一个人就绪即 UB，其余四人保持原定操作”。④ 的既有轴还可能藏有团灭后尚未执行的输入；③ 必须自行发现这些操作。有限预算和起点会影响结果。开关 `--no-cold-polish`、`--no-survival-starts`、`--no-genesis` 可分别用于消融实验。

`report.json` 分别记录打满时间的次数、无倒地证据、首次倒地帧、实际 UB 数及进攻效果覆盖。若阶段一找到了五人无倒地打到超时或击破王的起轴，会另存 `survival_start.json`；它只在发现种子上验证过。超时也可能已经减员。库存服务器未返回五人终态 HP，存活指标由详细命中日志推断；缺少详细日志时状态为未知。覆盖率以实际物魔命中伤害加权，只统计能识别的进攻效果；同一次施法在同一目标上的重复事件合并。保留末段减员的高伤轴，最终排名仍按确认种子的整场均伤。跨算法比较时应另外冻结各解，在同一批独立战斗种子上配对，并区分搜索重复次数和战斗重复次数。

## 用历史示范辅助固定队起轴

给 `construct` 传入 `--expert-model my-model.json`。模型是本地 JSON 数组，每个元素包含唯一的 `source` 字符串及 `rows` 对象。`rows` 的五个键为角色的十进制 unitId，值为该角色按先后排列的实际 UB 帧数组。帧从开战起计，允许同帧多发，没有发动 UB 的角色填空数组。模型可由历史同王同阵容的多个版本中各选一份代表构成。

```powershell
python -m mzq_search optimize construct battle.json --expert-model my-model.json --preserve-actions --budget 240 --out runs/demo
```

程序按相同角色数检索示范，试移植首发、前三发或一段释放帧，也试将示范帧与目标队 SET 回放的同序号帧折中。未覆盖的角色保持 SET。此类候选最多占该队生存起轴预算的一半，与常规起点按相同模拟指标竞争。报告里 `survival-starts` 的 `training_candidates`、`selected` 分别记录试过和保留的起点。`neighbors` 与 `pool` 需同时使用 `--inner-budget`，此时模型只进入已选定阵容的内层构造。不给模型时沿用原有搜索。

## 角色机制库和换人

### 从全服技能库查候选，再用账号练度验职责

全服角色卡按衣装保留不同的 unit ID，列出每个已解锁角色的职责、提供它的技能、动作、选靶与分支。比较按指定技能等级应用等级替换（RF），基础、星级及专武槽的差异可以逐项查看。同职责候选可能在开场、循环频率、目标、叠层或施放条件上完全不同。标为“限定单次面板优势”的比较只适用于表中那两个动作和对应练度。

```sh
python -m mzq_search.character_inventory game.db --as-of 2026-12-03 --prefix cn --out inventory
python -m mzq_search.character_roles build inventory/cn_units.jsonl --level 361 --version my-snapshot --out cards.json
python -m mzq_search.character_roles substitutes cards.json 112401 ally_tp --limit 10
```

在 `pool`、`neighbors` 中，`--duty-checks` 让一次确定失败的职责检查影响下一支阵容。对已有候选先用同一训练种子、全 SET 采集详细回放。只有队里已声明且满足练度的提供者都失败，才尝试换入同职责备选。报告记录换前、换后、重摸和最后留出阶段的结果。候选列表的次序在小预算下会影响能试到谁；证据不足、无符合者或王不匹配时，程序会给出原因。最终按整刀伤害复核，检查条件本身不参与伤害加分。

下面以“辅助能否在 1200 帧前让指定队友跨满 TP”为例。在版本匹配的账号画像中，`duty_profiles` 提取可用技能并保留原有运行时 ID。可用 `--cards`、`--instead-of` 和 `--limit` 对账号实际拥有的候选按职责排序；也可以重复传 `--provider` 指定要逐一试的人。

```sh
python -m mzq_search.mechanisms game.db players.json -o profiles.json
python -m mzq_search.duty_profiles profiles.json tp-ready --target 129601 --by-frame 1200 --cards cards.json --instead-of 112401 --limit 3 --out duties.json
python -m mzq_search optimize neighbors battle.json --pool players.json --swaps 1 --duty-checks duties.json --inner-budget 80 --budget 400 --out runs/role-check
```

`tp-ready` 依据回放记名的技能、提供者、受益人、实际入账和跨满事件。对于同一技能名下还有返还等效果的情况，要进一步复查支付顺序。字段 `skill_ids` 和 `action_ids` 可匹配一组 ID 中的任一个。`field-hit` 则要求所选部位收到角色攻击领域动作的命中，可指定窗口和最少命中数。要检查承伤，把原始王技设为 `hit` 的来源和动作、提供者设为目标，加 `min_remaining_hp: 1` 就能检查该次命中后仍存活；后续能否继续保护主力还要看之后的回放。

### 生成按账号练度生效的画像

从账号角色池的实际星级、技能等级和专武生成画像。角色源库、区服覆盖和中文名可以分开指定。用与 **运行中的引擎** 相同的已解密 SQLite 主数据和同一批练度；报告保留画像指纹，画像内含数据库文件哈希。角色池有练度变动时重新生成。

```powershell
python -m mzq_search.mechanisms character.db players.json --regional-db region.db --labels-db region.db -o profiles.json
python -m mzq_search.mechanisms query profiles.json --kind ATK --direction down --target-side enemy --min-targets 2 --min-duration 12
python -m mzq_search optimize neighbors battle.json --pool players.json --mechanisms profiles.json --swaps 1 --budget 1000 --out runs/mechanism-swap
python -m mzq_search optimize pool environment.json --pool players.json --mechanisms profiles.json --budget 1000 --out runs/mechanism-pool
```

画像关联 UB、实际生效的专武替换技能、普攻类型、开场与循环模式、目标侧与数量、范围、效果方向、基础量、持续时间和依赖动作。① 用画像筛出有输出与互补手段的队伍，② 从参考队的实际失败窗口查找承担相同功能的候选，二者都要提交真实模拟。报告中可追到原动作、候选动作、触发条件及覆盖不匹配。涉及印记、抗性、站位、额外伤害类型、装备状态等条件时，名义技能可用性与实战效果要分开验证。剩余未解码的动作保留原始字段。

对于已经能活下来的手动帧轴，还可在一次冻结回放里查找溢出的 TP 或主 C 伤害刚错过的增益窗口。试验工具据此只移动一个可辨认的 UB 输入，在独立种子上检查整刀。用法见 [TP 溢出与增益窗口实验](experiments/burst-polish.md)。

后续新经验的检索、反例记录和算子晋级流程见 [摸轴实验中的经验记录](AGENTS.md)。

## 检查两条轴从哪里开始走岔

在本目录执行以下命令。输入为单场 `/simulate` 的**返回值**（可包在单元素数组内）。建议两条轴使用同一引擎、资源、战斗设置、队伍练度和战斗种子，均开启详细日志。当前搜索器详细模式使用 `CalcStats=383`。仅检查历史回包时，无需启动服务。

```sh
python -m mzq_search diagnose baseline_trace.json --candidate candidate_trace.json --out diff.json
python -m mzq_search diagnose baseline_trace.json --candidate candidate_trace.json --checks my_checks.json --out diagnosis.json
```

`comparison` 检查回包可见的种子、参战单位和养成等字段，再分别对齐实际 UB、TP 收支、TP 跨满、技能开始、命中、每个队员首次被打到零血以及战斗结束。每条事件流均报告共同前缀和第一个差异。`full` 包含伤害和实际 TP 等数值，`structure` 关注事件帧、参与者和动作。多个表同帧出现变化时并列报告。归因还需要控制变量复跑。服务、数据库版本及回包未映出的请求参数由实验者核对。

可以只给一条回放和 `--checks`。[示例配置](examples/replay_checks.json) 使用虚构 ID，实际操作时用自己的角色、动作、目标部位和时间窗替换。`hit` 可按来源、目标、技能、动作和部位计命中行，同一跳命中多个部位可有多行。`tp` 可按来源、目标、技能、TP 变动类型、实际增量下限或是否使能量跨过就绪门槛筛选。起止帧均包含端点，`min_count` 默认 1。`before_event` 指定同一窗口内首个必须出现的锚点。两事件在同表同帧时可使用表内顺序，跨表同帧先后不明。结果带匹配帧和 `pass / fail / unknown`，轻量回包中的空表无法证明事件缺失。检查结果可用来决定下一个对照实验，各候选的分数仍取整场模拟结果。

### 快速定位同一技能的时序与实际效果变化

```sh
python -m mzq_search diagnose baseline_trace.json --candidate candidate_trace.json --compact --out compact.json
```

两份文件都是单场原生回包。先核对原请求中的 Boss、角色练度、引擎与数据库版本、战斗种子及两条轴的输入。命令再核对回包可见的条件。输入或五人实放 UB 相同，仍可能出现技能截断、某一跳伤害减少、TP 溢出或增益换了受益人，须继续检查事件。

`compact_comparison` 按来源角色与技能对齐两边各自的第 N 条记录。五张表分别对应实际 UB、技能执行、命中、TP、增减益。每组分别找最早的帧偏移和效果差异，同时保留同表内不同组换序的首个位置。打到多个部位的跳伤、实际 TP 入账、增益对象、覆盖时长及并列 UB 的千分位顺序均参与比较。相同 UB 时间戳内的角色视为并列，跨表同帧的先后须另查引擎。命中组单列该技能的记录伤害差；这与结算首蓝属于不同口径。

每张表给出变动组数，最多展示三组，先列有效果差异的组，再按首个差异帧排序。插入或少打一跳会改变后续序号，案例中的首差是复查起点。轻量回包的空表标为 `unavailable`。所有受检字段一致时，只能说明这一战斗种子的已采集事件一致。完整 HP 变化和击倒证据可用上方原有的 `diagnose` 查看。

### 计算同进合刀的满补上限

同一满 90 秒残王场景下，多人同时进场时，按实际结算顺序输入各自的单次实伤。例如 `python -m mzq_search.carryover --boss-hp 1660000000 --damages 514517092 514517092 514517092 514517092`。合刀补时按 +20 秒并向上取整。单人直接进残王须另查实际击杀帧。

### 检查两处操作是否互相影响

固定同阵容、练度和其余设置，另存只改 A、只改 B 的两份手动 UB 请求。下列命令自动合成同时改 A 和 B 的请求，在指定战斗种子上各打四场。A 和 B 可以各含多处改动，两者应作用于不同的手动 UB 项，合并后的各轨仍须有序。可由 Agent 根据首次分歧挑两个值得试的操作。

```sh
python -m mzq_search.axis_factorial baseline.json only-a.json only-b.json --seeds 17 43 --out interaction.json
```

对每个种子分别计算 `DAB - DA - DB + D0` 再取均值，正值表示同时改比把两个单改收益相加多出的伤害，负值表示少出的伤害。若要判断是哪项游戏机制产生交互，可用 `diagnose` 对照命中和 TP，再另设干预。

## 把攻击领域的末跳赶在结束前

已有手动轴可以启用 `--field-deadline`，例如在本目录运行：

```sh
python -m mzq_search optimize improve battle.json --field-deadline --budget 240 --out runs/deadline
```

该算子查找打到超时的回放，从一段能辨认来源的攻击领域伤害估计首跳延迟和跳伤周期。在同一动作、目标和部位已有更多跳数的旁证时，推算来不及结算的下一跳距离结束差几帧，尝试把对应的一发 UB 或相邻几发一起提前。同帧多部位按一跳处理，无法区分重叠来源时放弃对应推算。实际 TP、对其他队员和前序循环的影响，由公共搜索预算内的重新模拟验证。报告内 `field_deadline_trials` 记录实际送评的操作及预测依据。固定队从零建轴得到可辨认的手动操作后也可使用，默认关闭。

## 源码入口

| 文件 | 职责 |
|---|---|
| `mzq_search/optimize.py` | 四场景共用的选队、建轴、改轴与独立复核 |
| `mzq_search/axis_search.py`、`mzq_search/genesis.py`、`mzq_search/segments.py` | 初始控制策略及根据实际战斗事件生成 UB 候选 |
| `mzq_search/survival.py`、`mzq_search/action_completion.py`、`mzq_search/refinement.py` | 生存起轴、技能执行与冻结回放的一致性检查 |
| `mzq_search/mechanisms.py`、`mzq_search/role_swaps.py` | 从游戏库提取有效技能，根据实际作用窗口提出换人 |
| `mzq_search/roster.py`、`mzq_search/roster_model.py` | 角色池与约束、可行队伍采样、邻域换人和候选排序 |
| `mzq_search/search_sim.py` | 引擎调用、种子及角色顺序校验、模拟预算与去重 |
| `mzq_search/search_cli.py` | 命令行和可重放的输入、报告、冻结轴 |
| `mzq_search/replay_diff.py`、`mzq_search/replay_checks.py` | 对齐同条件回放、逐条检验指定的机制事件 |
| `mzq_search/field_deadline.py` | 根据攻击领域的实际跳伤周期及战斗截止帧生成候选 |
| `mzq_search/operators.py`、`mzq_search/evaluate.py` | 指定实验配方时使用的显式换序、块平移及配对评分 |

新的子命令提供无需事先指定改动位置的搜索。原有 `plan`、`run` 和 D5 配方也可继续使用。研究依据见[搜索方法说明](experiments/research-notes.md)。

---

## 运行显式配方实验

```powershell
cd tools/mzq_search
```

用内置教学轴离线查看局部换序。教学轴的帧数是人为构造的，用于展示操作编码。

```powershell
python -m mzq_search plan examples/demo.json examples/d5.json
```

运行战斗实验需要可以访问的 PCRCalculator **.NET 模拟服务**。默认地址是本机 8080；如服务地址不同，可指定 `--endpoint`。复现 D5 时，把自己保存的 MZQ_D5_Replay.json 放在本目录的 inputs/ 下，使用对应 2026 年 11 月人马射手的游戏资源和历史练度。完整基线与运行输出保存在本地。建议通过 `--engine-label` 填写实际使用的引擎提交和数据版本，这个标签由使用者提供。

```powershell
python -m mzq_search run inputs/MZQ_D5_Replay.json examples/d5.json --out runs/d5-01 --engine-label "填入实际引擎和资源版本"
```

使用一个新的输出目录。服务不可用或响应无法校验时，程序以非零退出码结束，在已创建的目录留下状态和已完成阶段的报告。报告的 completed_simulations 统计完整阶段，传输中断时服务端实际已执行的场数可能更多。

## 读懂结果

- 第一阶段用 00:56 的四个输入位置，保持各角色次数，枚举可可萝、银莲、银莲、阿拉克涅的不同顺序。角色行和该角色第几发都从 1 起计。
- 第二阶段取第一阶段搜索种子上均伤最高的轴，移动两次银莲输入并保留二者的当前间隔。两个算子均把阶段输入作为第一个候选，平分保留阶段输入。JSON 中的偏移可以直接更换。
- 最终候选在搜索阶段结束后冻结，用另一组种子和最初原轴配对复核。若候选恰好等于原轴，每个复核种子只模拟一场。样例的搜索种子为 2 个、复核种子为 3 个；这样安排方便快速试跑，扩大测试时应换用新的独立种子。采样均伤和蓝字使用不同口径。
- `report.json` 含输入和配方哈希、算子版本、种子、阶段排名、相同种子下的伤害差以及实际 UB 发动时间。`stage_N_winner.json` 是各阶段最佳输入。最终保留原轴 `baseline.json` 与 `frozen.json`，两份都是能再次提交给 /simulate 的请求数组。即使留出种子表现较差，也保留冻结候选，方便检查搜索过拟合。
- 预算按单场计数。各阶段共用搜索种子来比较候选，还会预留原轴和冻结候选的复核预算。一个阶段预算不足以完成全部配对时会报告所需预算。默认配置预算为 64，12 种顺序、最多 7 种平移和最终复核合计最多 44 场。

已完成的实测见 [11 月 D5 人马射手实验 01](experiments/D5-2026-11.md)，其中包含独立种子结果与复现命令。

## 放入新想法

若已有算子能表达想法，只编辑 examples/d5.json 中的 hypothesis、stages、操作位置和参数。每一阶段的算子接收上一阶段的胜者。配方模式接收帧模式输入，选中的输入需带可区分的时间及同帧顺位。

新的移动类型实现为 `operator(request, recipe) -> list[Candidate]`。在 mzq_search/operators.py 的 OPERATORS 与 OPERATOR_VERSIONS 中注册，用一个小测试确认角色、练度、锁定输入及同帧语义符合预期。已注册的显式配方算子是 reorder_slots 和 shift_block。agent 可以根据回放调整配方或提出新的算子实现。

运行回归用例：

```powershell
python -m unittest discover -s tests -v
```

测试使用教学帧轴检查同帧编码及锁定输入。用于测试评分、留出复核及错误处理的本地 HTTP 替身返回合成数据，仅验证接口协议。

## MZQ 接口

- [PCRCalculatorServer/API.md](../../PCRCalculatorServer/API.md)
- [帧模式输入队列](../../Assets/Scrips/Elements/Battle/AutoubManager.cs)

### 多角色示范邻域

给已有的 `--expert-model` 加上 `--joint-windows`，可在固定队从零构造和给定轴优化中同时修改几名角色的 UB 操作。算法在示范中查找 90 帧内有多名队员开 UB 的时刻，取前后约 8 秒的共同片段，按当前实放帧作同一时间平移，保留各角色相对先后；也会尝试共享角色的整轨组合。每轮最多使用三分之一的候选名额，是否晋级由战斗模拟决定。五人均有示范时会尝试保留其中一人的当前操作。阵容搜索启用受保护的固定队内层搜索后也可使用此参数。

### 用开打前的王机制检索历史五人组

从本目录运行 `python -m mzq_search.frameworks catalog.json --profile new_boss.json --limit 5`。也可用 `--encounter 123` 查询已入库的王。默认只投票给目标月份之前实录过的完整五人组，并排除目标模型跨月的全部记录。每个历史配置等权、配置内各队均分，默认按优势属性重合加权。输出候选五人、来源及各项相似度。得分是检索票数，伤害要另行回放。`--mode popular` 查看不计属性的流行队，`--mode mechanisms` 试验六类机制相似度加权。该选项在历史整王留出评测中未稳定改善前五候选。`--explain` 显示供体与新王共有和仅新王具有的机制标签。`--retrospective` 放开月份限制。

外部 JSON 目录使用 `{"schema":1,"profiles":[...],"cases":[...]}`。每个 profile 提供正整数 `encounter`、`model`、月份 `month`（YYYY-MM）及七个字符串数组 `weakness`、`parts`、`stats`、`ub_actions`、`main_actions`、`target_counts`、`description`。按相同词表填标签；双方均空的机制项跳过，只有一方有标签按零重合。每个 case 是含 `encounter` 与五个不同角色整数 ID 组成的 `team` 的对象。目录与新王使用同一套标签口径。模型只读，不改变既有摸轴搜索。

### 按打法和角色分工组建五人队

场景 1（账号角色池）和场景 2（给定五人搜邻域）可以读取私有组队框架。每个框架声明要解决的具体问题，例如“能打两个计伤部位”“主力出手时能维持满血”。每项列候选角色、证据权重和证据出处。同一个人可同时承担多项职责。以下数字是用于说明格式的虚构角色 ID。

```json
{
  "schema": 1,
  "frameworks": [{
    "id": "范围主核与定向支援",
    "required_boss_tags": ["多计伤部位"],
    "roles": [
      {"id": "多部位输出", "candidates": [{"unit": 1, "weight": 3, "evidence": "逐击记录中覆盖全部计伤部位"}, {"unit": 2}]},
      {"id": "实发前充能", "min": 2, "candidates": [{"unit": 3}, {"unit": 4}, {"unit": 5}]},
      {"id": "爆发前满血", "candidates": [{"unit": 3, "min_build": {"rarity": 6}}, {"unit": 6}]},
      {"id": "增伤", "candidates": [{"unit": 4}, {"unit": 7}]}
    ],
    "incompatible": [[2, 5]],
    "requires_any": [{"unit": 1, "partners": [3, 6]}]
  }]
}
```

`min` 为所需的不同提供者人数，默认 1，0 表示可选。多个职责可以共用一人。权重默认 1，可用非负数表达同一框架内的证据偏好。核心必须出场时可用单候选的必选职责；两人不能同上时用 `incompatible`；某人出场就至少要有指定伙伴中的一人时用 `requires_any`。只有全部 `required_boss_tags` 均由调用者确认的框架参与组队。可以在分类时把某个召唤体列为“可被命中”但不给“多计伤部位”标签。

候选的可选 `min_build` 按职责检查最低练度，支持整数 `level`、`rarity`、`rank`、`uniqueEqLv`、`uniqueEq2Lv`。缺失对应字段或数值不足时，该角色仍可通过自己满足的其他职责入队。只传 ID 无法取得有练度门槛的职责资格。

从本目录运行以下命令。预览接受完整角色对象或账号可用的 ID 数组，真实战斗的 `--pool` 需要含练度的完整角色对象。

```sh
python -m mzq_search.party_frameworks roles.json --pool account.json --boss-tag 多计伤部位 --limit 10
python -m mzq_search optimize pool battle.json --pool account.json --party-frameworks roles.json --boss-tag 多计伤部位 --teams 12 --budget 300 --out runs/framework-pool
python -m mzq_search optimize neighbors battle.json --pool account.json --party-frameworks roles.json --boss-tag 多计伤部位 --swaps 1 --teams 8 --budget 240 --out runs/framework-neighbors
```

每个框架从证据候选中挑出五个不同的可用角色，保留账号的锁人、排除和换人半径。在邻域中允许保留未在框架中标注职责的原队员。每项职责取本队权重最高的前 `min` 人相加，可选职责取第一人。平分时依次比较每位成员最强职责的权重合计、换人数量和角色 ID。多个适用框架按输入顺序轮流贡献候选并去重。这个分数只决定送哪些阵容去搜索。队员站位、充能是否落在主核、伤害和生存仍要由真实模拟检验。

真实搜索将框架候选与常规探索分享名额，保留可行的原队用于邻域对照。不同框架可以给出此前没有整队出现过的组合。最终报告 `stages` 的 `party-frameworks` 条目标出实际测试到的匹配阵容、每个职责由谁提供、伙伴条件，以及相对原队的进出角色。缺人或对应王标签未满足时，常规探索继续。
