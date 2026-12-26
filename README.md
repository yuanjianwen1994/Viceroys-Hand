# 风暴之城-总督之手 (Viceroy's Hand)

面向《风暴之城》（Against the Storm `v1.11.5R`）的**严格只读实时状态解析与数学优化决策辅助系统**。  
提供零 Python 依赖的独立 Windows 桌面客户端（原生 **Edge WebView2** 桌面窗体，直接复用与局域网副屏完全一致的高可读性网页排版与暴风暖炉视觉设计，支持置顶、精简悬浮与插件一键装卸）。

> **设计红线 — 严格只读（Read-Only）**：绝不修改游戏存档或游戏进程内的任何数值、资源、声望与规则；只做“读取状态 + 数学规划求解 + 操作建议展示”。
>
> **无需接入大模型（LLM）即可使用全部完整功能**：本工具的全部核心能力——包括 **500ms 实时状态读取、危机预警、HiGHS 线性规划最优派工、资源瓶颈影子价格、反事实 LP 蓝图估值、风暴微操组合求解与出发前 0-1 背包规划**——均由本地精确数值算法与运筹学求解器纯离线完成（单次求解约 10–20 ms），**不依赖 LLM、不需要 API Key、不需要联网、也不需要独立显卡**。网页端右下角的“本地 AI 顾问 Q&A”仅作为完全可选的附加闲聊问答扩展，不配置不会影响任何实时读取、推荐与求解功能。

---

## 一、系统架构与工作原理

```mermaid
flowchart LR
    Game["《风暴之城》游戏进程<br/>Unity Mono (v1.11.5R)"] -->|"只读 500ms 采样<br/>(Doorstop v4 + AtsLiveBridge.dll)"| Bridge["本地环回只读端点<br/>http://127.0.0.1:27182"]
    Save["Save.save / MetaSave.save<br/>(LocalLow 自动监听)"] --> Telemetry["TelemetryManager<br/>四态遥测状态机"]
    Bridge -->|"/api/health, /api/state, /api/db"| Telemetry
    Telemetry -->|"SettlementSnapshot"| Engine["AdvisorEngine 核心求解管线<br/>机制建模 · HiGHS LP · 风暴组合 · 评分器"]
    Engine --> Desktop["Edge WebView2 统一桌面端<br/>同款排版 / 置顶悬浮 / 一键装卸插件"]
    Engine --> Web["QuietThreadingHTTPServer<br/>0.0.0.0:8765 局域网副屏"]
```

### 1.1 只读实时内存采集（C# 桥接插件）

在 [`bridge/AtsLiveBridge.cs`](bridge/AtsLiveBridge.cs) 与 [`bridge/bridge_manager.py`](bridge/bridge_manager.py) 中实现：

- **无侵入加载**：通过 **UnityDoorstop v4.6.0**（`winhttp.dll` + `doorstop_config.ini`）引导游戏加载轻量 DLL `AtsAdvisorBridge\AtsLiveBridge.dll`。安装前自动检测 `BepInEx` 或第三方 `winhttp.dll` 防止冲突，并记录 `.ats_advisor_manifest.json` 以便随时一键干净卸载。
- **游戏主循环采样**：`Entrypoint.Start()` 挂载 `SceneManager.sceneLoaded`，创建隐藏常驻物体 `BridgeBehaviour`，每 **0.5 秒**在 `Update()` 中读取 `MainController.Instance` 与 `GameController.Instance.GameServices`：
  - 局内状态：群落/难度/P1–P20 威望、季节与倒计时、声望/焦躁/敌意与各来源分解、物种人数/空闲/当前与目标满意度/偏袒、建筑工位与激活配方、仓库存货、消费/燃料权限、订单、疫腐囊肿与净化之火。
  - **公平防剧透（Fair Play）**：空地扫描严格判断 `gl.wasDiscovered`，仅输出玩家视野内已探索的空地、资源点、矿脉与事件；未开雾空地绝不透视。
- **本地只读 HTTP 输出**：监听 `127.0.0.1:27182`，仅提供只读 GET 接口：`/api/health`、`/api/state`、`/api/db`（将游戏运行时的真实 567+ 建筑、75+ 物品及本地化词典回传 Python 端缓存至 `game_db_live.json`），以及 `/api/icon`（当游戏运行时按需只读裁切玩家本机图集中的物种头像、货物、建筑、群落、基石与商人图标，仅缓存在用户本机 `%LOCALAPPDATA%\ViceroysHand\icons\` 下且绝不打包分发）。

### 1.2 四态遥测状态机（TelemetryManager）

在 [`ats_advisor/telemetry.py`](ats_advisor/telemetry.py) 的 `TelemetryManager.poll()` 中根据实时插件与本地存档状态自动切换：

| 数据源 `source` | 触发条件 | 网页 / 桌面端显示 |
| :--- | :--- | :--- |
| `live_bridge` | 插件健康且版本匹配 `EXPECTED_BRIDGE_VERSION`，局内实时采样 | `LIVE 500ms 实时直连`（主菜单无未完存档时显示 `LIVE 已连接 · 大地图/主菜单`） |
| `live_menu_preview` | 插件健康但在主菜单/大地图，同时存在近期未完结 `Save.save` | `LIVE 已连接 · 主菜单（预览上次未完存档）` |
| `save_fallback` | 插件版本过期（`bridgeOutdated`）或 15s 冻结（`bridge_frozen`） | `SAVE 存档回退模式（插件待重启更新 / 实时连接超时）` |
| `save_file` | 未安装插件或游戏未运行时，基于文件大小与纳秒时间戳缓存 | `SAVE 存档自动监听模式` |

---

## 二、核心算法与数学求解过程

所有游戏机制常数与公式均对照游戏程序集解析并在 `ats_advisor/` 中实现。在任意局势快照 $`\mathcal{S}`$ 下，单次全链路求解（`AdvisorEngine.analyze`）由纯数学算法本地完成，耗时约 **10~20 ms**（无需调用任何 LLM）。

### 2.1 精确游戏机制模型（`ats_advisor/mechanics.py`）

1. **物种声望阈值递增（`species_resolve_threshold`）**  
   每次靠高满意度获得 1 整点声望后，该种族下一点声望阈值按腐化值（Decadence）递增（威望 P15 及以上额外 `+1`）：

```math
\theta_r(R_r) = \theta_{r,0} + \lfloor R_r \rfloor \cdot \left(d_r + \mathbb{I}[P \ge 15]\right) + \Delta\theta_r
```

2. **满意度转声望速率（`species_rpm`）**  
   对应游戏内 `ResolveReputationCalculator.CalculateReputationFor`，转换为每分钟声望（Reputation/min）：

```math
\mathrm{RPM}_r = 60 \cdot \min\!\Big(r_{\max},\; \max\!\big(0,\; \rho_{\text{res}} \cdot \mathrm{Resolve}_r \cdot N_r \cdot \rho_{\text{pop}} \cdot \beta_r \cdot m_{\text{eff}}\big)\Big)
```

   当人口 $`N_r < N_{\min}`$ 或 $`\mathrm{Resolve}_r < \theta_r`$ 时 $`\mathrm{RPM}_r = 0`$。

3. **敌意分级与「焦躁降敌意陷阱」（`hostility_level_info` / `impatience_forecast`）**  
   - 游戏敌意等级每 100 点升一档（ $`L = \lfloor H / 100 \rfloor`$ ）；风暴期每档敌意累计附加 `-6` 满意度（基础 `-2` + 风暴谜团 Looming Darkness `-4`；狐狸免疫森林敌意惩罚）。
   - 完成指令获得声望时会降低女王焦躁（正常 `-1.0`，威望 P14 及以上 `-0.5`）；由于焦躁会抵消一部分敌意，若当前距下一敌意档位的缓冲小于减焦躁导致的敌意回弹量，系统将提前发出 `IMPATIENCE_TRAP` 警告，建议**风暴期暂缓交任务、等进入雨季再交付**。

4. **燃料/食物续航与疫腐病预测**  
   结合火塘燃料允许表、P7（食量 `×1.5`）、P8（服务消耗 `×1.5`）、P11（疫腐囊肿生成 `×2.0`、腐化速率 `×1.5`）和 P18（献祭燃速 `×1.35`），计算剩余燃料/食物安全秒数及所需防腐站除疫员人数。

### 2.2 HiGHS 线性规划供应链与派工求解（`ats_advisor/lp_optimizer.py`）

在规划窗口 $`H = 600\text{s}`$（速率制）下，调用 `scipy.optimize.linprog(..., method="highs")` 联合求解工位指派、配方原料替代、燃料/食物消耗、服务需求满足、贸易变现与战略囤积。

- **决策变量**：
  - $`w_{b,r,c} \in [0, W_b]`$ ：在建筑 $`b`$ 运行配方 $`r`$（原料组合 $`c`$ ）的工人数，有效产出率计入雨朋克引擎 `+25%` 速度加成、种族舒适标签 `+10%` 双倍产出期望以及当前已开雾资源点/农田/矿脉约束；
  - $`f_g`$ ：火塘可燃物 $`g`$ 的燃烧速率；
  - $`c^{\text{food}}_g`$ ：居民基础饱腹食物消耗速率（优先消耗生食以保留高级复合食物冲击满意度）；
  - $`u_n \in [0, 1]`$ ：物种对第 $`n`$ 项复杂食物/衣物/服务需求的满足比例；
  - $`s_g, k_g`$ ：富余物资变现（乘以 P10 交易系数）与建材/工具战略囤积速率；
  - $`\xi_{\text{food}}, \xi_{\text{fuel}}, \xi_{\text{blight}}, \xi_g \ge 0`$ ：大罚项松弛变量（惩罚权重 `-400` 至 `-50000`），**确保即便极度缺粮缺煤时 LP 依然 100% 可行**并精准指出短缺项。
- **核心约束组** $`A_{\mathrm{ub}} x \le b_{\mathrm{ub}}`$ ：

1. **总劳动力守恒**（扣除守火人与正在处理空地事件的侦察员）：

```math
\sum_{b,r,c} w_{b,r,c} \le N_{\text{avail}}
```

2. **建筑工位上限**：

```math
\sum_{r,c} w_{b,r,c} \le W_b, \quad \forall b
```

3. **物料流守恒**（对每种物资 $`g`$，总消耗速率减去总产出与松弛速率不超过当前库存折算供给率）：

```math
\text{Consume}_g(w, f, c^{\text{food}}, u, s, k) - \text{Produce}_g(w) - \xi_g \le \frac{I_g}{H}, \quad \forall g
```

4. **生存硬约束**：热量总供给 $`\ge`$ 种群食物消耗速率、燃烧总时长 $`\ge`$ 火塘消耗速率、净化之火产出 $`\ge`$ 囊肿需求速率。

- **瓶颈影子价格（Shadow Prices）**：  
  求解完成后直接读取每个物资守恒约束 `good:g` 的对偶乘子 $`\pi_g`$（过滤松弛边界数值产物 $`\ge 40000`$ ），归一化得到该物资的边际价值：

```math
\lambda_g = \max\!\left(0,\; \frac{-\pi_g}{H} \times 100\right)
```

  $`\lambda_g`$ 越高，说明多获得该物资越能显著抬升全村净目标（如工具/金属/特定建材）。

### 2.3 反事实 LP 蓝图估值（`evaluate_blueprints`）

对于蓝图三选一中的每张候选建筑 $`b^{\star}`$ ，调用 `evaluate_candidate_building` 将 $`b^{\star}`$ 作为虚拟已建建筑加入当前定居点，在完全相同的库存与劳动力约束下重跑一次 HiGHS LP：

```math
\Delta V(b^{\star}) = V_{\text{LP}}(\mathcal{B} \cup \{b^{\star}\}) - V_{\text{LP}}(\mathcal{B})
```

随后在 [`ats_advisor/evaluators.py`](ats_advisor/evaluators.py) 中综合打分：

```math
\mathrm{Score}(b^{\star}) = 1.4\,\Delta V(b^{\star}) + S_{\text{synergy}}(b^{\star}) - P_{\text{afford}}(b^{\star})
```

其中 $`S_{\text{synergy}}`$ 量化了物种复合食物/服务匹配人数、燃料/工具/贸易包等核心赢点引擎加成、建材升级（木板权重高于布/砖并计入同一建筑 2 工位拥挤的递减收益，避免纯建材高造价建筑虚高）与资源点契合度；$`P_{\text{afford}}`$ 计入威望 P6 起的 1.5 倍建造成本与当前仓库建材缺口惩罚。

### 2.4 风暴生存与微操组合求解（`ats_advisor/storm_solver.py`）

1. **离散 $`(k, r_{\text{fav}})`$ 组合搜索**：  
   $`k`$ 仅枚举「恰好将敌意降 1、2、… 个整数档所需的伐木工撤回人数」以及 `0` 和全撤；$`r_{\text{fav}}`$ 枚举所有合法可偏袒物种（自动跳过蝙蝠等不可偏袒物种）。对每组 $`(k, r_{\text{fav}})`$ 调用 `project_species_resolve(..., season=2)` 预测风暴期各族满意度，按以下目标排序选出最优解：

```math
J(k, r_{\text{fav}}) = -1000 \cdot N_{\text{leaving}} + 5 \cdot \min(\mathrm{Resolve}_{\min},\; 10) - 1.5\,k - 0.3\,\mathbb{I}[r_{\text{fav}} \neq \varnothing]
```

   即**优先保住无人离村，其次拉高最低安全边际，同时尽可能少撤伐木工保留木材供给**。

2. **火塘献祭兜底**：若全撤伐木工加偏袒仍有人在风暴跌破 `0`，按**煤炭（-80/档）→ 木材（-50/档）**（若持有深渊礼物基石则补充水藻 -50/档）顺序求解最小献祭档位，并计入 P18 献祭燃速加快修正。
3. **非风暴期冲声望偏袒**：枚举 $`r_{\text{fav}}`$ 最大化全村总 $`\mathrm{RPM}`$ ，同时保证不被偏袒种族的目标满意度不跌入离村警戒线。

### 2.5 出发前 0-1 背包规划（`MILP`）与全场景评分器（`ats_advisor/evaluators.py`）

- **出发点背包规划**：使用 `scipy.optimize.milp` 在出发点数预算 $`B`$ 内求精确最优建筑/特性/物资携带组合：

```math
\max_{x_i \in \{0, 1\}} \sum_i v_i x_i \quad \text{s.t.} \quad \sum_i c_i x_i \le B
```

- **基石评价**：结合当前经济/敌意/时间窗口评分，并显式对比「**拒绝领取 +10 琥珀**」基准（低于基准时直接推荐拒绝拿钱）；
- **难度 × 生态群落 × 多季保留线与两步前瞻贸易（`v1.2.0`）**：
  - `compute_strategic_reserves` + `biome_resource_profile` 结合威望等级（P0–P20）、群落砍树副产物与稀缺资源、P2 风暴/P6 建材/P7 食量/P8 服务修正，自动锁定不可再生核心资产（`Parts` / `Tools` / `Wildfire Essence`）与覆盖至下一次完整风暴结束的口粮燃料保留线；
  - `evaluate_trade` 采用象棋式两步前瞻评估，在 P10–P20（商人收购价 `0.5x` 减半）下默认禁止贱卖普通物资，优先推荐免减半的商路与城镇好感复利；仅当出售超额盈余或贸易包能够立刻促成高净收益买单（如强力特性、工具或 P19 开地税）时，才生成「买卖连招」。
- **多流派胜利路径引擎与人口里程碑规划（`v1.3.0`）**：
  - `detect_settlement_archetype` 自动识别当前战局最契合的五大主流赢法（贸易与琥珀引擎、工具开箱与事件流、满意度冲刺流、高压敌意与雨朋克牺牲流、快速指令节奏流），推荐健康扩编目标人口区间（如 22–38 人）并提示 2 级（14 人）/ 3 级（20 人）火塘降敌意门槛，同时在流民评价与复合食物消费控制中避免机械缩人或误锁已稳定量产的复合食物；
  - `evaluate_trade` 除两步前瞻出售/商路外，新增 **六大类商人买入推荐**（高 ROI 特性、工具、可助物种突破阈值的复合食物/奢侈品、当前指令/空地事件/基建缺口物资、低价优质工坊原料与紧急救灾补给）；
  - **「暴风暖炉总督案台」视觉重构（Web 与桌面版）**：随雨季/晴季/风暴切换动态氛围、含声望阈值刻度的种族满意度条、商队买卖标签与自动同步本地缓存的原版游戏图标。
- **空地事件紧急度与临时工作减益 + 封印关卡连续任务链（`v1.4.0`）**：
  - **空地事件紧急度与临时减益（Working Effects）联动**：精确比对事件惩罚爆发倒计时与剩余工时，在晴季末/风暴前模拟临时减益是否会致物种离村并给出「等雨季再开工 / 立刻开工+兜底」指令，同时为商人买入提供精确缺料；
  - **封印关卡（Sealed Forest）4 阶段连续任务链**：自动识别封印群落、引导追踪古老封印、评估当前阶段 3 选 1 分支进度、预警风暴瘟疫并在库存与商人处保护/优先购入封印任务物资；
  - **统一 Edge WebView2 桌面端**：原生桌面窗体直接承载网页版「暴风暖炉」布局，消除旧桌面排版拥挤问题并将单文件体积精简至 ~51 MB。
- **基石选择与女王指令 8 维联动决策引擎（`v1.5.0`–`v1.6.0`）**：
  - **实时插件 `v1.6.0` 全量状态导出**：从游戏进程导出基石/特性完整描述与 `effectRole`、`ICornerstonesService.GetDeclinePayoff()` 动态拒绝琥珀、待选女王指令的 `OrderModel.GetLogics(...)` / `GoodLogic`、访问商人的真实收购清单 `desiredGoods`，以及每类资源点/矿脉/鱼塘的主产物与真实**副产品（`extraProduction`）**；
  - **地图资源 + 副产品完整联动**：不再仅靠生态介绍文本判断地图资源，而是联立原生节点、树木副产、矿脉以及各资源点掉落的副产品；对地图确无来源的空头采集速度/产量加成直接降分并预警，对每分钟输送线/一次性发放则正确保留高分；
  - **分流派并行推荐标记**：蓝图、基石、指令与待建生产建筑面板均并行计算五大流派（贸易/工具/满意度/控敌雨朋克/指令农牧流）各自首选并挂标，流派分化时一目了然；
  - **生产建筑修建决策（`construction`）**：扫描已解锁但尚未建造（且排除建造中）的工坊、服务建筑、防腐站与匹配已开空地节点的营地/矿井，结合 P6 建材齐备度与 LP 净收益给出可立刻动工的修建清单；
  - **商人拒收与不可交易物资过滤**：严格拦截「净化之火」、雨水、燃料棒等不可交易物品，以及当前来访商人 `desiredGoods` 拒收列表之外的商品，杜绝错误卖货推荐。
- **实机数据对齐、P20 机制纠偏与决策评分重构（`v1.7.0`）**：
  - 修复 `AtsLiveBridge.cs` 与 `GameDB` 中 Unity `ascensionIndex` 从 0 开始导致的威望等级少 1 级问题（确保 P10 商人半价、P19 开地税、P20 离村焦躁在实机中精准生效）；
  - 统一全库与评价器的真实 Unity 物品/建筑 ID（`Blight Fuel`、`[Mat Processed] Pipe`、`[Crafting] Salt`、`[Mat Raw] Plant Fibre`、`Hearth Parts`、`SmallFarm`、`Druid`、`Grove`、`Academy`），修复实机下净化之火始终为 0 的误报及管道未被锁定的漏洞；
  - 修正核心机制公式：风暴每级敌意惩罚 `-6/级`（基础 `-2` + 风暴谜团 `-4`）、偏袒漠视惩罚 `-5`、火塘降敌意献祭仅限煤炭（`-80`）/木材（`-50`）、P8 服务双倍耗（替代原燃料误算）、P11 囊肿双倍生成、P18 献祭燃速加快，以及木材/煤/油/海洋精华真实燃烧时长；
  - 重构 LP 与评分系统：隔离紧急松弛项避免蓝图评分爆炸、补齐间歇泉泵与在勤侦察员计数、按生态沃土（如沼泽地拦截农场）与年收获节奏重估农场、修正第 1 年雨季延迟观望与蓝图重随次数判定、补齐服务建筑被动特效与牧场/温室/粘土坑评价；
  - 基石/特性评分拆分正负面子句并剥离 `<sprite>` 标签，防止负面副作用与“伐木工的工具”等名称子串误触发加分，补齐《不让女王看见》/《反叛精神》/《迷雾穿刺》等 P20 核心基石估值、同档数值倍率区分与在场物种需求校验；
  - 对齐 P20 运营微操：指令暂缓/卡焦躁控敌意提示、多复杂食物防暴食锁控（保留 1 种量产倍增热量、锁定多余第 2/3 种）、护火者种族推荐与雨朋克舒适度 1–2 档（+5/+10）展示。
- **资源点尺寸分级、大地图商队纠偏与火山城升级决策联动（`v1.8.0`）**：
  - **资源点尺寸（Small/Large/Gigantic）与营地星级严格匹配**：从游戏本体资源资产提取全部 51 种资源点/湖泊的 `resourceSize` 与 `minGrade`（小型 1 级 / 大型·巨型 2 级），在 LP 优化器、蓝图三选一与修建建议中**严禁推荐小型（Primitive）采集营地采集仅剩的大型/巨型资源点**，并基于 `Available Field Resources` 自动剔除已采空的资源点；
  - **大地图商队与出发背包精准对齐**：按游戏 `CaravanPickSlot` 逻辑从 `villagers` 精确还原每支商队的已显现物种人数与未知槽位（`?`），严格遵守公平模式不剧透未揭露物种，按 `bonusEmbarkGoods`/`bonusEmbarkEffects` 计分，修正真实基础出发点数（`3 + 天赋 + 世界效果`）、商队槽位数限制并过滤旧版冗余选项；
  - **火山城（Smoldering City）升级全链路联动**：提取 7 座主城建筑共 99 项升级树与货币成本，在大地图界面新增**火山城升级推荐**（含前置解锁 1 步前瞻，如黑曜石档案 Lv.5 → Lv.6 雨朋克发动机），并将已解锁的火山城 `MetaPerksState` 加成与功能开关（雨朋克、贸易路线、消费控制、蓝图重选、矿井升级、产速、双倍产出、燃料减耗、献祭时长、商人折扣等）全面融入 LP 与所有决策器。
- **其他场景**：流民暴风雪前暂缓接收提示、空地开荒最佳雨季/晴季窗口与 P19 琥珀税检查。

---

## 三、快速下载与使用（零 Python · 无需 LLM）

普通玩家**无需安装 Python，也无需配置任何大模型 / API**：直接前往 GitHub **Releases** 下载最新版本即可获得 100% 完整实时决策功能：

1. **下载运行**：
   - 下载单文件可执行程序 `Viceroys-Hand-v1.8.0-win64.exe`（或下载 `.zip` 压缩包解压得到中文命名的 `风暴之城-总督之手.exe`），双击启动。
2. **安装只读实时插件**：
   - 程序会自动从 Steam 注册表与 `libraryfolders.vdf` 定位《风暴之城》安装目录（若为自定义路径可点击「**选择游戏目录**」）。
   - 在**未启动游戏时**点击「**一键安装实时插件**」，之后正常启动游戏；进入定居点后状态灯会变为绿色的 **`LIVE 500ms 实时直连`**。
3. **单屏游玩 / 局域网副屏**：
   - **单屏置顶**：点击右上角「**📌 置顶**」或「**🪟 精简悬浮**」可切换为紧凑置顶状态栏；点击「**⚙️ 设置与状态**」可切换游戏目录或配置可选本地 AI 接口。
   - **局域网副屏**：桌面端启动同时会在后台运行 `0.0.0.0:8765` 网页版，点击右上角「**📋 副屏地址**」即可复制地址并在平板/手机/第二台电脑浏览器中打开（首次启动时请在 Windows 防火墙弹窗允许**专用网络**访问）。
   - 注：出于安全考虑，Doorstop 插件装卸、游戏目录修改与 AI 接口保存仅限本机 `127.0.0.1` 调用。

---

## 四、目录结构、源码运行与自行构建

```text
├── ats_advisor/            # 核心决策引擎与服务端
│   ├── config.py           # 路径探测、打包资源解析、环境变量与用户配置
│   ├── game_db.py          # 游戏数值/中英双语词典加载与实时 DB 融合
│   ├── telemetry.py        # 双模式实时桥接 + Save.save 四态状态机
│   ├── mechanics.py        # 游戏核心公式（阈值、RPM、敌意、疫腐、P1-P20）
│   ├── lp_optimizer.py     # HiGHS 线性规划供应链与影子价格求解器
│   ├── storm_solver.py     # 风暴撤木工/偏袒/献祭/冲声望组合求解器
│   ├── evaluators.py       # 蓝图/基石/指令/流民/商路/空地/MILP背包评估
│   ├── advisor.py          # 统一汇总引擎与优先级预警生成
│   ├── icons.py            # 本机图标缓存、游戏桥接抓取与暗黑奇幻矢量徽章兜底
│   ├── desktop_app.py      # Edge WebView2 原生桌面壳层与置顶/精简/目录选择器桥接
│   ├── server.py           # QuietThreadingHTTPServer (0.0.0.0:8765) + SSE
│   └── web/index.html      # 桌面端与局域网副屏共享的暴风暖炉统一界面
├── bridge/                 # C# UnityDoorstop 只读桥接插件及构建脚本
├── data/                   # 已提取的 v1.11.5R 静态数据库与双语词表
├── scripts/                # 数据提取脚本、图标生成与 PyInstaller 打包脚本
├── tests/                  # Pytest 单元与端到端回归测试（63 项）
├── run_advisor.py          # 统一入口（支持 --mode desktop / web / hud / cli）
└── viceroys_hand.spec      # PyInstaller 单文件打包配置
```

### 从源码运行与构建

```powershell
# 1. 创建虚拟环境并安装核心依赖
python -m venv .venv
.venv\Scripts\pip.exe install -r requirements.txt

# 2. 启动统一 WebView2 桌面端 + 后台局域网服务
.venv\Scripts\python.exe run_advisor.py --mode desktop

# 3. 命令行单次诊断输出
.venv\Scripts\python.exe run_advisor.py --mode cli --once

# 4. 运行单元测试
.venv\Scripts\pip.exe install pytest
.venv\Scripts\pytest.exe -v

# 5. 重新打包独立单文件 .exe（需安装 pyinstaller & pillow）
.venv\Scripts\pip.exe install pyinstaller pillow
.venv\Scripts\python.exe scripts\build_exe.py
```

- **可选本地 AI 顾问扩展（默认关闭，不接不影响核心功能）**：仅当你想在网页版右下角使用自然语言追问时，才需对接任意 OpenAI 兼容 `/chat/completions` 接口（如 LM Studio），通过右上角「⚙️ 设置与状态」弹窗或环境变量配置：
  - `ATS_LLM_URL`（默认 `http://127.0.0.1:1234/v1`）
  - `ATS_LLM_MODEL`（默认 `google/gemma-4-e4b`）
- **重新编译 C# 实时插件 (`AtsLiveBridge.dll`)**：修改 `bridge/AtsLiveBridge.cs` 后运行 `powershell -ExecutionPolicy Bypass -File bridge\build_bridge.ps1`（依赖游戏目录 `Managed/*.dll` 与 .NET Framework 4.x `csc.exe`）。

---

## 五、开源协议

本项目主体代码基于 [MIT License](LICENSE) 开源；`bridge/vendor/doorstop_4.6.0/` 中附带的第三方预编译组件 **UnityDoorstop v4.6.0** 遵循其原有的 [LGPL-2.1 协议](bridge/vendor/doorstop_4.6.0/LICENSE)。
