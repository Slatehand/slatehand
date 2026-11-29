# store/

L3 持久化：schema v38 项目 JSON 的唯一读写入口，完整领域校验（L0 `models/validation`）与原子落盘
（revision compare-and-swap + fsync + `os.replace`）。

- `__init__.py`：`StructuredDirectorStore` facade。直接定义核心 public 方法（`path`、`exists`、`create_project`、`read`、
  `execute_director_read`、`observed_generation`、`update_generation`、`recover_interrupted_submissions`、`read_asset`）与持久化私有助手
  （`_atomic_write`、`_editable_document`、`_ingest_asset` 等）；其余 public 方法经 `__getattr__` 路由到 `domains/` 中同名同签名的方法。
- `asset_content.py`：媒体预览复用同一版本项目文档的资产索引。逐文件校验长度和 SHA-256，文件身份或修改时间变化时重新校验。
- `document_read.py`：项目列表、快照、Generation 观察与 Store 写入共用最近项目的严格解码结果。每次读取检查 `project.json` 的文件身份，文件更新后重新解码。
- `pipeline.py`：统一写骨架 `commit_mutation(store, *, loader, mutator)`：loader 读取并做 CAS 与编辑期校验，mutator 做 L2 变换与回执，
  需要写入时调用一次 `_atomic_write`。`_atomic_write` 只在三处被调用：pipeline、`create_project`（独占创建）、
  `delete_assets`（文件暂存回滚必须包裹写入）。
- 变更日志：`_atomic_write` 落盘后把新文档拆成实体索引，与上一版比较得到改动的实体键，记入
  [`../change_journal.py`](../change_journal.py) 中按 project.json 路径进程内共享的日志。`revision_matches` /
  `accept_rebase` / `concurrent_write_conflicts` 用它判断落后的写请求是否真的冲突；作用域外 `revision_matches` 等价于相等比较。
- `_domains.py`：项目设置及各业务域 collaborator 的集中装配。
- `domains/`：按域组织的 Store 方法（见其 README）。

`_atomic_write` 每次都读取当前权威版本，要求新 revision 恰好 +1、`workspace_layers` 不回退、环境库变化满足主流程门禁，
随后写临时文件、fsync、原子替换。应用请求事务期间写入会被捕获，与回执合并为一次落盘。

新增 public 方法：在对应域类中实现即可，无需改 facade。
