# 现场数据导入模板

所有时间字段必须为带时区 ISO-8601；数量、工时和速度必须填写单位。导入顺序：产品/BOM → 路线/工序 → 设备/能力 → 工装/切换矩阵 → 日历/停机 → 订单 → MES 实绩/回执。导入前执行唯一键、关联键、枚举、时间区间和单位校验。

现场数据到达后，先执行无副作用校验并归档报告：

```bash
python3 backend/tools/validate_production_dataset.py ./backend/data_templates \
  --report ./artifacts/production_dataset_validation.json
```

校验通过后执行离线回放预检。该命令只读取 CSV，不写入 APS 或伪造 ERP/MES 结果，会输出每个订单的路线工时、设备候选数量、物料状态和阻断原因：

```bash
python3 backend/tools/replay_production_dataset.py ./backend/data_templates \
  --report ./artifacts/production_replay_report.json
```

报告中的文件 SHA-256、字段错误、关联错误和回放结果应与现场数据基线一并归档，再进入数据库导入和历史排程回放。

校验和回放均通过后，使用事务化导入器写入隔离数据库。导入器会再次校验文件，按源更新时间保护旧数据，并在任一行失败时回滚整批；BOM 中无替代组的物料按 AND 计算，同一 `substituteGroup` 按 OR 计算：

`calendar.csv` 支持可选的 `break_start`、`break_end` 或 JSON `break_periods` 表达班中休息；旧的 `break_minutes` 表示班次尾部休息。两种语义必须由现场确认并锁定规则版本。

```bash
PYTHONPATH=backend python3 backend/tools/import_production_dataset.py ./backend/data_templates \
  --report ./artifacts/production_dataset_import.json
```

该脚本覆盖客户、产品、BOM、路线、工序、设备及能力摘要、工装主档、工装实例、工装切换矩阵、日历、停机、物料和订单；正式版本且关联完整的冻结任务会写入任务表，MES 报工会写入 `t_mes_actual_execution`，并执行任务/订单/工序/数量/时间校验。MES 回执、设备事件和状态查询会保留原始证据，并在字段包含正式版本、批次和任务边界时更新下发/补偿状态；无法确认映射的字段只归档到 `t_int_production_baseline_row`。不能用空模板结果替代现场联试。
