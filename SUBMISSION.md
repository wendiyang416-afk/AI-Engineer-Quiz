# 提交说明

## 1. 交付信息

- Fork：<https://github.com/wendiyang416-afk/AI-Engineer-Quiz>
- 分支：`feat/add-new-quiz`，从收到题目时的 `3aa137c` 开始，未 rebase、未 squash、未 amend
- 最终 commit SHA 与提交历史见交付邮件；`git log --oneline 3aa137c..HEAD` 可复核
- 运行环境：Python 3.12，uv

## 2. 运行与验证

```bash
uv venv --python 3.12
uv pip install -e '.[dev]'

export KEEPSTACK_AI_ENABLED=false
export KEEPSTACK_OCR_ENABLED=false

uv run --no-sync python -m keepstack seed        # 原有演示数据：24 个素材、3 个集合
uv run --no-sync python -m keepstack quiz-seed   # 本题场景数据：19 个素材
uv run --no-sync python -m keepstack             # http://localhost:8000 ，admin / admin
uv run --no-sync python -m pytest -q
```

Windows PowerShell 下环境变量写作 `$env:KEEPSTACK_AI_ENABLED="false"`。

`quiz-seed` 可重复执行：按内容哈希复用已有行，不会产生重复素材。

## 3. 页面操作路径

1. 登录后进入 Library。
2. 左侧 Collection 选择 Harbor Campaign。
3. 顶部搜索框输入 `harbor`。
4. Include tags 依次输入 `approved`、`campaign` 并回车；Exclude tags 输入 `internal` 并回车。
5. 结果 14 条。排序可选 Created: newest first 或 oldest first，底部翻页，每页 12 条。
6. Export CSV 导出当前条件下的全部匹配，不受当前页限制。

生效条件以标签形式显示在结果上方，点击单个标签可移除，Clear all filters 清除全部。

## 4. 实测结果

- 自动化测试：43 passed，2 skipped。原有 22 条全部通过，新增 21 条。
- 场景查询返回 14 条；第一页 12 条、第二页 2 条，跨页无重复、无遗漏。
- 导出 14 行加表头，字段顺序为 `uuid, title, description, filename, media_type, tags, created_at`。
- 含中文、逗号、双引号、换行的字段经 CSV 解析后与库内值一致；零条结果时仅输出表头。
- 未登录访问列表与导出均返回 401；`limit=0`、`offset=-1`、`limit=abc` 返回 422。
- 关键词仅含符号时返回 0 条；同一标签同时包含与排除时返回 0 条。
- 修改标题、描述、标签后，下一次查询与导出立即反映修改。
- 浏览器实测：筛选面板与生效条件显示正常，场景结果 14 条、每页 12 条、翻页正确；导出成功并提示条数；清除筛选后回到全部素材。

## 5. 主要取舍

- **列表与导出共用一个查询构造器。** `search._build_query` 同时服务分页列表与导出，筛选与排序一致由构造保证，不依赖两边重复写条件。
- **标签与集合用 EXISTS 子查询。** 包含标签取交集、排除标签取并集，且一行素材只会被计数和分页一次。
- **排序统一追加 `a.id`。** 创建时间相同的素材有固定次序，数据不变时跨页不重不漏；有关键词时也遵守所选排序，不再强制按相关度。
- **导出格式。** RFC 4180 转义、`\r\n` 换行、UTF-8 带 BOM，Excel 直接打开中文不乱码；多标签用 `; ` 分隔并按名称排序。
- **接口收敛。** 列表与导出恒为 active 素材加关键词模式，移除了 `status`、`mode` 入参，避免语义搜索绕过筛选；原有单标签参数 `tag` 保留为 `include_tags` 的别名。
- **边界输入。** 非法分页参数由 FastAPI 校验返回 422；关键词非空但没有可索引字符时返回空结果，而不是放宽为不限制。
- **前端竞态。** 列表请求带序号，快速切换条件时只渲染最新一次结果；修改筛选或排序后回到第一页。
- **新增组件。** `keepstack/quiz_data.py` 仅用于生成可复现场景数据，不参与线上逻辑。

## 6. 修复的现有缺陷

1. 有关键词时排序被强制为 `bm25`，忽略所选排序。
2. 排序缺少唯一兜底键，创建时间相同的数据跨页可能重复或遗漏。
3. 关键词只含特殊字符时生成空的 FTS 查询并触发 500。
4. `collection_id` 用真值判断，`offset` 缺少校验。
5. 标签与集合使用 JOIN，计数与分页存在行放大风险。
6. 前端 `api()` 发送 JSON 时未指定 method，浏览器直接抛错，登录表单、详情页加标签、新建集合与新建用户均不可用。已在独立提交中修复。

## 7. 限制与未完成项

- 只验收关键词搜索，语义搜索入口已隐藏，相关接口未改动。
- 窄屏 880px 以下侧栏改为堆叠在内容上方，筛选面板需要滚动才能看到；桌面宽度下功能完整。
- 新增测试使用 FastAPI TestClient，需要 httpx；CI 安装步骤已补充该依赖。
- 分页与导出一致性在数据不变的前提下成立，不提供跨请求快照；导出为同步请求，未做异步任务。
- 标签名本身包含 `; ` 时，CSV 单元格仍可解析，但按分隔符切分会与多标签混淆。
- 侧栏标签与素材类型的统计数字覆盖全部 active 素材，不随当前筛选联动，页面已注明。
- 未做线上部署，未向上游提交 PR。
