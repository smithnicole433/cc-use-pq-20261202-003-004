# 非急救转运身份交接台

出发机构登记转运区间、目的地、指定接收人和一次行程使用的患者代号。承运方安排具备资格的司机、随车照护人员和车辆。乘务人员须分别用自己的设备凭据确认，病区和随车人员共同完成起运签认，随车人员和指定接收人共同完成到达签认。每次接收都将当前责任、实际签认人、所用资格和办理版本写入冻结回执。系统处理合成的非急救转运和身份交接，不判断医疗需求，也不发送急救调度指令。

## 运行与操作

需要 Python 3.11 及其 SQLite 3.35 以上版本，无第三方依赖。从项目目录运行：

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q transferdesk tests
python3 -m transferdesk demo
python3 -m transferdesk succession-demo
python3 -m transferdesk initialize
python3 -m transferdesk create-master
python3 -m transferdesk serve
```

演示启动回环服务，登记合成机构、人员与车辆，完成起运签认、在途资格暂停及复核，再在指定照护点确认到达。临时目录随演示结束清理。日常实例默认定位本机回环端口 8061。`--db` 和 `--master` 可为不同实例选择独立路径。服务信任本机管理员、系统时钟与文件权限，设备凭据只交付登记的设备持有人。

登记员使用 `import-roster` 导入权限为 `0600` 的 UTF-8 JSON。顶层是对象，可含下列表中的数组。每个数组最多 100 项，按名册依赖顺序处理，一项失败则整批回滚。

| 数组 | 每项字段 |
| --- | --- |
| `employers` | `code`、`label`、`kind`、`region` |
| `workers` | `code`、`employer`、`display`、`role` |
| `vehicles` | `code`、`carrier`、`label`、`capabilities` |
| `worker_certificates` | `code`、`worker`、`start`、`finish` |
| `vehicle_certificates` | `code`、`vehicle`、`start`、`finish` |

机构类型包括出发医院等服务机构 `facility`、承运机构 `carrier` 和家庭照护点 `household`。医院岗位有预约人 `planner`、病区交接人 `ward`、接收人 `receiver` 和审计员 `auditor`。承运机构可登记调度员 `dispatcher`、司机 `driver`、随车照护员 `escort` 和审计员。家庭照护点只登记接收人。车辆装备支持 `wheelchair`、`stretcher`、`lift`。

时间都是 UTC Unix 秒，以半开区间计算。预约窗口最长 12 小时，最晚可安排在当前时间之后 14 天。窗口重叠的转运不可占用同一位司机、随车照护员或车辆。已经承接但尚未交付的转运继续占用资源，哪怕原计划窗口已过。人员和车辆资格须覆盖派遣时核定的剩余计划区间，签认当下也需要有效。重新签认时会以当时登记的资格和照护事实为准。

## 设备与终端

登记员使用 `issue-badge` 为指定人员签发有到期时间的独占设备文件，命令只显示保存的位置。服务将设备与人员和登记代次关联，数据库中只保存关联元数据。停用人员、停用机构或登记设备退出会使旧凭据无效。主密钥单独保存，机构编号、患者代号和设备密钥不写入服务访问日志。

设备操作可用 `python3 -m transferdesk.client --help` 查看。终端的 `submit` 从文件或标准输入读取一项操作的 JSON。加上 `--badge` 指定经办人自己的凭据；`work` 列出本人可见转运，`pending` 列出本人参与的待签认交接。命令结果以 UTF-8 JSON 返回。

在网络暂时不可用时，`python3 -m transferdesk.terminal_queue --help` 中的 `prepare` 只在独占本机文件内暂存请求。恢复连接后由操作者运行 `send`，这时才取得服务挑战并签认。应用成功或明确业务拒绝后可通过 `status` 查看返回，连接或认证暂时失败会保留待发状态。重试原内容应沿用其请求编号。

## 回环 API

客户端先把 `badge`、`request`、`action` 和 `body` 作为 JSON 发送到 POST `/v1/challenges`。验证服务下发的操作、期限和正文摘要后，客户端针对一次性挑战和本次操作计算设备证明。它将同一请求加上 `challenge` 和 `response` 后发送到 POST `/v1/commands`。成功响应位于 `data`，拒绝位于带稳定代码的 `error`。命令用有效的新设备挑战重试，已成功的写操作按同一人员、请求编号和正文返回原结果。

| 操作 | 正文与条件 |
| --- | --- |
| `request-trip` | `code`、`destination`、`receiver`、`patient_alias`、`carrier`、`window_start`、`window_end`、`equipment` |
| `amend-trip` | 起运前提交 `trip`、`version`、`carrier`、`receiver`、`window_start`、`window_end` 和 `equipment` |
| `cancel-trip` | 本机构的预约人用 `trip`、`version` 和 `reason` 取消尚未起运的转运 |
| `assign-crew` | `trip`、`version`、新 `plan`、`driver`、`escort`、`vehicle` |
| `release-crew` | 调度员用 `trip`、`version`、`plan` 和撤回原因，释放起运前派遣。原因可选 `crew_unavailable`、`vehicle_not_present`、`schedule_conflict` |
| `acknowledge` | 两名乘务人员分别提交 `trip` 和 `plan` |
| `refresh-crew` | 在途中由调度员用 `trip`、`version` 和新 `plan` 重新核对同一组资源，之后再次确认两位乘务人员 |
| `open-custody` | `trip`、`version`、新 `ceremony`、`kind` 和 `patient_alias` |
| `confirm-custody` | 指定经办人提交 `ceremony` 和同一 `patient_alias` |
| `abort-custody` | 发起人员使用 `ceremony` 取消自己未完成的签认 |
| `review-trip` | 调度员或预约人用 `trip`、`version` 复核预约风险或在途资格 |
| `view-trip`、`list-trips` | 按 `trip` 查阅，或用可选的 `after`、`limit`、`stage` 查询 |
| `list-receipts` | `trip` 必填，可按回执序号 `after` 和 `limit` 查询 |
| `pending-stamps`、`view-audit` | 可选 `after` 和 `limit`，审计记录限定本方机构 |
| `register-succession` | 一方调度员登记承继协议：`code`、`origin`、`successor`、`region`、`effective_at`、`trips`（明确预约编号清单，至多 100 项）；双方须为同服务区不同承运法人，清单内预约当前由原方承担且未起运 |
| `certify-succession` | 协议双方各自的调度负责人用本人设备证明 `agreement`；两侧都证明后协议状态为 `agreed`，同侧重复证明拒绝 |
| `consent-succession` | 清单内行程的出发医院预约人提交 `agreement`、`trip`、`version`，对该单单独认可；可早于生效时点 |
| `withdraw-succession-consent` | 出发方预约人在行程起运前用 `agreement`、`trip`、`version`、`reason` 撤回认可；若已切换则把承运身份退回原方并关闭新方未完成派遣 |
| `switch-succession-trip` | 新方调度员在协议已双方证明、当前时间不早于 `effective_at`（半开区间含起点）且本单认可有效时，用 `agreement`、`trip`、`version` 切换；原派遣与开放交接在同一事务关闭并记录去向 |
| `prepare-succession-crew` | 新方调度员在切换前用 `agreement`、`trip`、`plan`、`driver`、`escort`、`vehicle` 准备独立班组；资源必须全部属于新方且资格覆盖计划区间、遵守独占，不写入正式派遣 |
| `reconcile-succession` | 双方调度员核对本机构协议（可带 `agreement`），把等待期间原方已起运/已取消的条目终结为 `origin_continued` 或 `canceled` |
| `list-successions`、`view-succession` | 分页列出或查阅协议、双方证明、逐单状态、认可/撤回/切换冻结事实与班组准备；仅协议当事承运方调度/审计或范围出发医院预约/审计可见 |
| `list-succession-appointments` | 按 `agreement`（可选）、`after`、`limit` 列出承继预约概要：窗口、装备、阶段、逐单状态与准备班组；任何投影都不含患者代号或指定接收人 |

交接种类包括起运 `pickup` 和到达 `arrival`。病区只能把起运签认发给现任随车照护员。到达签认由现任随车照护员发给预先指定的接收人。两个阶段都要核对患者代号；系统仅在最相关环节向有权交接的人显示代号。签认发起后仍要在接收时重新核验原发起人的设备与资格。接收一经确认，责任、版本、回执和事件统一提交。

## 暂缓与对账

登记员用 `status`、`withdraw-cert` 和 `retire-badge` 停止对象的资格。起运前受影响的资源可释放并重新派遣。在途资格变动只暂缓进一步签认，当前责任和独占资源继续归原承运方。重新启用后由调度员重新核对原人员与车辆及目的地资格，乘务人员分别确认新派遣代次。先前的照护事实仍然存在。

`roster-report`、`qualification-history` 和 `review-active` 均接收独占 JSON 文件，分页上限为 80。名册报告需要 `employer` 和 `type`（`worker` 或 `vehicle`），可传 `at` 和标识游标 `after`。资格历史需要 `type` 和 `code`。派遣复核可按 `after` 继续处理下一页。时钟导致的资格过期即使尚未复核也会阻止新的窗口签认。`inspect` 在本机检查冻结回执、当前照护事实、内部引用和审计链。

## 有限承继协议

承运机构把同一服务区内的部分已预约业务交给另一独立承运法人时，不直接改写预约的承运机构，而是登记一份**有限承继协议**。协议编号、两家承运法人（`origin` 原方与 `successor` 新方）、服务区 `region`、生效时点 `effective_at` 和获准预约清单 `trips` 全部冻结；清单是明确的预约编号，协议不自动覆盖其他服务区、其他医院或未列入的预约。数据库版本升至 2，旧库初始化时只追加承继表，既有数据与审计链不动。

办理顺序与责任边界：

1. **登记与双方证明**：协议可由任一方调度员用本人设备凭据登记，但登记人必须是协议当事机构的 `dispatcher`。随后原方与新方调度员分别调用 `certify-succession`，各自的设备、人员代次、资格编号和证明时刻冻结在 `succession_certifications`；两侧齐备后协议才是 `agreed`。非当事调度员证明返回 `forbidden`，同侧重复证明返回 `succession_already_certified`。
2. **生效前准备**：协议等待生效期间，新方调度员可用 `list-succession-appointments` / `view-succession` 查看自己需要确认的预约概要（窗口、装备、阶段、认可状态），并调用 `prepare-succession-crew` 用**新方自有**司机、照护员和车辆准备独立班组。准备记录不进入 `plans`、不改变 `trips.current_plan`；使用原方人员或车辆会被 `forbidden`/资格校验拒绝，准备资源之间与正式派遣一样遵守窗口独占。新方此时看不到患者代号，`view-trip` 对未切换预约返回 `not_found`，也不能调用 `assign-crew`。
3. **逐单认可**：清单内每一趟未起运行程，由该行程出发医院的 `planner` 调用 `consent-succession` 单独确认，认可时冻结预约版本与经办人证明；认可可以早于生效时点。没有本单认可时 `switch-succession-trip` 返回 `succession_consent_required`。
4. **生效临界点切换**：只有 `now >= effective_at`（半开区间含起点）、协议已双方证明、本单认可有效且行程仍未起运时，新方调度员的 `switch-succession-trip` 才把该单 `carrier` 改为新方并把状态置为 `switched`。切换在一个事务内关闭原方当前派遣（`plans.closed_at='succession_handover'`）并作废开放交接，原派遣编号记录在 `succession_scopes.origin_plan_closed` 与审计事件中，资源随即回到可安排状态。临界点前一秒切换返回 `succession_not_effective`；同一请求编号重试返回首次结果，不产生第二次切换。
5. **切换后派遣与出发**：切换后原方调度员对该单的 `assign-crew`、原乘务对旧计划的确认均被拒绝；新方按常规 `assign-crew` 使用本机构资格资源，两名乘务分别 `acknowledge`，病区发起、新方随车照护员确认起运，冻结回执的 `carrier`/`from_employer`/`to_employer` 按切换后的实际责任写入。之后到达签认与既有流程完全一致。
6. **等待期间原方已起运**：若协议等待生效时原方已合法起运，该趟始终留在原方并由原方办完；切换返回 `succession_trip_started`，`reconcile-succession` 把条目终结为 `origin_continued`，新方任何接口都不能接办。
7. **认可撤回**：出发方预约人在起运前可 `withdraw-succession-consent`。切换前撤回只把条目置为 `withdrawn` 并停用新方准备班组，原方派遣不受影响；切换后撤回会在同一事务内关闭新方未完成的派遣、作废其待签认、把承运身份退回原方（版本递增），条目保留 `switch` 冻结事实并置为 `withdrawn`。撤回后新方旧计划的签认返回 `no_plan`、开放交接返回 `ceremony_ended`；系统**不会**把新方确认过的人员车辆自动派给原方——原方必须用自己的资源重新 `assign-crew`（测试用备用班组完成重新安排与起运），而新方资源仍可用于新方自己的其他预约。
8. **查账隔离**：所有承继动作都写入带校验链的 `events` 并按受众登记 `event_access`。协议事件受众为两家承运方；逐单认可/切换/撤回事件受众还包括出发医院。切换前的行程事件只受众于当时的参与机构，切换后的派遣与交接事件按新的 `participant_orgs` 投送，因此任一方审计员的 `view-audit`、`list-receipts`、`view-trip` 都按**实际承担事实**区分历史；`view-succession` 向双边调度/审计和范围出发医院提供完整的协议冻结记录。`inspect` 新增承继一致性检查（双方证明、切换后承运身份、切换事件、撤回退回身份、准备班组归属），合成名册端到端测试见 `tests/test_succession.py`（`python3 -m unittest discover -s tests` 共 34 项），`python3 -m transferdesk succession-demo` 经回环 HTTP 演示临界点、隔离与全链。
