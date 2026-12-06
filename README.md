# Hospital FMI EMPC Clean

从既有项目选择性复制的研究工作区。原目录不删除、不修改。主入口为`run_cosim_audit_and_report.py`；`run_cosimulation_empc.py`是其FMI通信辅助模块，单独运行采用示例调度，不等同于ICNN主实验。

## 目录

- 顶层：联合仿真/审计、气象与内扰生成、快速测试、模型源码。
- `numerical_experiment/chilled_water_optimization`、`src`：依赖闭包内的优化器与网络，`param`为已训练权重。
- `cooling_load_pred`：保留预测及相关权重；主实验实际用当前冷量持续值预测，未自动修正其已知算法缺陷。
- `data/荣军医院`：保留离线案例和预测数据，以及广东代理电价原文件。
- `data/raw_hospital/20160801_0806`：一批同步医院原始BMS记录，供后续校准。
- `WeatherRoom`：2016杭州ERA5 EPW、MOS、来源与校核；不是气象站逐时实测。
- `cosim_fmu/standard_interface`：新路径重新导出的运行FMU；`fmu_archive`只保留原FMU追溯，不作为可迁移运行版本。
- `experiment_20261116`、`experiment_20261030`：历史完成实验及必要审计，不会被新的默认输出覆盖。
- `outputs/current`：新运行输出；可通过`HOSPITAL_OUTPUT_DIR`另行指定。
- `docs`：数据审计、场景边界、下一步建议。历史文档内原绝对路径是出处，不代表运行依赖。

## 环境和快速测试

推荐使用已有64位`D:/python/python.exe`；安装依赖见requirements.txt。没有复制旧虚拟环境，不在本次整理中安装或升级任何包。

当前环境未安装xgboost；它只影响可选XGB/AdaBoost训练与XGB推理。主FMI/ICNN链路不依赖它，需要时另装`requirements-forecast-optional.txt`。旧版数据预处理演示因输入文件从未提供而不保留；原始数据和审计说明仍在资料区。

保留的LSTM及MinMaxScaler是旧版整体序列化资产，加载前按迁移清单核验哈希；不要把未知下载的pickle放入模型目录加载。旧Scaler来自sklearn1.3.0，本机1.7.2会给出版本警告，三步推理已能执行，但这不证明旧模型预测精度。完整训练复现需另建匹配原版本的环境，不能据此直接声称预测已经验证。

```powershell
& 'D:/python/python.exe' -B '本目录/smoke_test.py'
```

快速测试包含文件清单/语法、依赖导入、PICNN/FICNN权重、数据时间、FMU14个输入以及一个900秒物理推进。只写`outputs/smoke_test`，不重跑7天。

## FMU与天气路径

新源码使用相对`WeatherRoom/...mos`路径；工具在导出和加载FMU时从项目根目录运行。原FMU包含旧绝对路径，不能靠改XML修正。请用官方API重新导出：

```powershell
& 'D:/MWORKS/Sysplorer 2025a/External/python64/python.exe' -B '本目录/export_clean_fmu.py'
```

需要已打开可连接的Sysplorer2025a、许可及本机Buildings13；安装位置可用`BUILDINGS_PACKAGE`、`MWORKS_PYTHON`配置，详见脚本。导出保存到独立输出，再验证并安装至新目录；不修改原FMU。搬到别的目录后应重跑快速测试；源码、数据路径由`__file__`解析，无需旧项目存在。

## 新实验

```powershell
$env:HOSPITAL_OUTPUT_DIR='本目录/outputs/quick'
& 'D:/python/python.exe' -B '本目录/run_cosim_audit_and_report.py' --steps 2 --iterations 30 --skip-export
```

短测会正常显示未完成672步，不能按7天完成判定。整周使用`--steps 672 --baseline`，耗时可能很长。实际浙江价格取得后提供672行`time_s,price_cny_kwh`并加`--price-csv 文件`；默认仍是经授权的广东2026年3月RTP代理，不是真实浙江TOU。

## 使用边界

本整理只迁移路径及依赖，不修正原研究算法或设备约束。此前7天能跑通但工程验收未通过：供水最高24.91°C、冷机切换252次、63次安全监督、冷量平衡代理残差260.88kW；费用差不是冰蓄冷独立收益。合成内扰、假定TES3650/500/700及原预测器时序缺陷仍需后续研究，详见docs/PROJECT_STATUS.md。

`case_study.py`保留为离线研究入口，不是实际FMU主入口，其旧实验逻辑/未来信息回退不在本次整理中变成“已修复”。气象和内扰生成脚本会改写当前模型/输入，日常复现实验无需重复执行。
