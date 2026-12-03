# 成员C第一阶段页面记录

此文件记录第一阶段单案例页面的口径。当前 `src/member_c/app.py` 已切换至成员 B 第二阶段的只读交付 `outputs/member_B_stage2/handoff_v1/index.json`，使用 `catalog_id` 选择事件；当前接入方式见 `README_member_C_stage2.md`。页面不重新计算事件、峰值、面积或台风关联。

## 运行

```powershell
.\.venv-wind\Scripts\python.exe -m pip install -r requirements/legacy/requirements-member-c.txt
.\.venv-wind\Scripts\python.exe -m streamlit run src/member_c/app.py
```

浏览器打开终端显示的本地地址。页面启动时会按`manifest.json`核验全部文件清单和SHA-256；任一结果被改写、缺失或跨版本混用时停止读取。

## 页面结构

- 区域事件：事件选择、时次滑块、逐时GeoJSON足迹、JMA路径、对象质心、风浪峰值位置、事件时间序列、连接边与导出。
- 固定点过程：27°N、125°E风速/波高双轴曲线、逐时阈值、候选事件区间、峰值和状态计数。
- 证据与版本：run_id、schema/算法/规则版本、事件与对象计数、待复核连接、阈值来源和结果边界。

## 边界

- 当前是历史案例回放，不是实时预报页面。
- 默认使用实验绝对阈值，只能称“测试阈值下的候选过程”。
- 区域事件族和固定点事件分别展示，不推定ID一一对应。
- 页面只在路径源文件SHA-256仍与B运行清单一致时叠加台风路径。
- `climatological_percentile`与`operational_risk`尚未接入，不显示伪造结论。
- A保存的四轮预报暂未进入页面；跨预报循环事件匹配属于后续阶段。

## 测试

```powershell
.\.venv-wind\Scripts\python.exe -m unittest tests.test_member_c -v
.\.venv-wind\Scripts\python.exe -m unittest discover -s tests -v
```

成员C当前4项测试与项目全部21项测试已通过。浏览器已检查区域事件、固定点过程和证据与版本三个标签页。
