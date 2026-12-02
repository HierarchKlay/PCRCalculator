### 摸轴框架的研究依据

以下为算法设计参照。作者的实验结论适用于各自算例，PCR 的增益须在相同模拟预算下单独检验。

| 决策 | 原始研究 | 在会战里的用法 |
|---|---|---|
| 在何处产生 UB 候选 | Churchill、Saffidine、Buro 将持续动作纳入实时战斗搜索。[AIIDE 论文](https://davechurchill.ca/publications/pdf/aiide12-combat.pdf) | 从原轴回放提取 TP 满、技能命中或角色阵亡等事件，在相邻帧试探，同时保留可跨事件的大步移动。每次改动后重新模拟下游。 |
| 无基线时怎样起步 | Churchill、Buro 在《星际争霸》中用不同单位的控制脚本组成起点；Gaina 等在游戏中滚动搜索动作序列。[脚本组合](https://davechurchill.ca/publications/pdf/combat13.pdf) · [滚动搜索](https://rdgain.github.io/assets/pdf/papers/gaina2020rhea.pdf) | 先比较全员 SET、不同角色暂缓等低维操作组合，给每队保留若干不同节奏，再局部重建。整场离线回放允许回头更改早期决定。 |
| 如何扩大改轴范围 | Ropke、Pisinger 用多种拆除与修复算子竞争，根据历史效果调节调用频率。[Transportation Science](https://doi.org/10.1287/trsc.1050.0135) | 将阵亡前一簇 UB 同时撤下，再在事件窗口重插。要声称实现自适应 ALNS，还需实际记录并更新算子权重。 |
| 如何保留有潜力的低分队 | Mouret、Clune 用行为描述符分格存放各格优胜者。Fontaine 等将同类方法用于构筑炉石卡组。[MAP-Elites](https://arxiv.org/abs/1504.04909) · [卡组实验](https://digitalcommons.njit.edu/fac_pubs/7452/) | 能打满、差少量 HP 才能越过致死节点、不同 UB 节奏可分别保留代表。阵容成员差异可帮助覆盖候选，不能单独代替战斗轨迹差异。 |
| 如何给候选分配预算 | Li 等的 Hyperband 用逐批淘汰分配越来越高的单候选资源。[JMLR](https://jmlr.org/papers/v18/16-558.html) | 给每队早期轴探索的最低预算；晋级者可以同时增加搜索步数和估计伤害用的种子数。这两项分开计数。固定一个弱轴反复换种子只能更精确地估计那条轴。 |
| 如何区分真实提升和种子噪声 | Glasserman、Yao 分析了公共随机数比较的方差条件。[Management Science](https://business.columbia.edu/faculty/research/some-guidelines-and-guarantees-common-random-numbers) | 先冻结挑战轴，在独立种子上用同一组种子打原轴与挑战轴，报告逐种子伤害差和打满率。严重分歧的轨迹可能令公共种子的降方差作用减弱。 |
