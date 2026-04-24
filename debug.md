# Debug Session: web-loading-stuck
- **Status**: [OPEN]
- **Issue**: 网页平台打开后按钮点击无明显响应，页面表现为持续加载或结果区无反馈。

## Reproduction Steps (Repro Steps)
1. 启动本地网页平台。
2. 打开 `http://127.0.0.1:8000/`。
3. 点击任一功能按钮，例如“执行预处理”。
4. 观察页面是否返回结果、错误信息，或持续处于加载感知状态。

## Hypotheses & Verification (Hypotheses)
- [ ] Hypothesis A: 前端初始化阶段抛错，导致后续流程未正确执行。 | Evidence: Pending
- [ ] Hypothesis B: 点击事件已触发，但请求未真正发出。 | Evidence: Pending
- [ ] Hypothesis C: 请求已发出，但后端处理真实 Excel / ASR 时阻塞。 | Evidence: Pending
- [ ] Hypothesis D: 请求返回了错误，但前端没有稳定显示。 | Evidence: Pending

## Verification Conclusion (Verification)
待补充 pre-fix / post-fix 对比证据。
