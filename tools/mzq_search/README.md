# MZQ 摸轴实验基座 0.1

用于固定五人队、给定帧轴的邻域实验。包含 Python 标准库实现、示例帧轴与两阶段 D5 实验配方。Python 3.10 或以上，从仓库根目录进入本目录。原型通过命令行和 JSON 供人或 agent 调用。

## 运行实验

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

若已有算子能表达想法，只编辑 examples/d5.json 中的 hypothesis、stages、操作位置和参数。每一阶段的算子接收上一阶段的胜者。当前版本接收帧模式输入，选中的输入需带可区分的时间及同帧顺位。

新的移动类型实现为 `operator(request, recipe) -> list[Candidate]`。在 mzq_search/operators.py 的 OPERATORS 与 OPERATOR_VERSIONS 中注册，用一个小测试确认角色、练度、锁定输入及同帧语义符合预期。已实现的算子是 reorder_slots 和 shift_block。可选的 agent 将来可以从回放提出假设，生成一份配方，或在需要时提出新的算子实现。原型执行给定配方，未接入 LLM。

运行回归用例：

```powershell
python -m unittest discover -s tests -v
```

测试使用教学帧轴检查同帧编码及锁定输入。用于测试评分、留出复核及错误处理的本地 HTTP 替身返回合成数据，仅验证接口协议。

## MZQ 接口

- [PCRCalculatorServer/API.md](../../PCRCalculatorServer/API.md)
- [帧模式输入队列](../../Assets/Scrips/Elements/Battle/AutoubManager.cs)
