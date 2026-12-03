# VIS-02：持久地图、稳定身份与点选协议

完成日期：2026-11-03；冻结版本：vis-02-20261103-v1。承接 VIS-01，不改写已发布科学结果或生产预报活动指针。

## 交付结果

- 同一组件生命周期只创建一个 MapLibre 实例。换帧、换变量通过 GeoJSONSource.setData 和色标更新完成，不重建地图或重新注册监听。
- 组件身份由资料版本、manifest 哈希、案例与轮次确定，排除帧、变量、底图和选点。旧生产单轮预报也改为稳定 key；指定时刻两版对比以版本对为身份，切底色版本时保留地图实例。
- 更新期间暂不显示未齐备的画布。全部动态 GeoJSON 数据源就绪、地图 render 后才提交最新帧的标题与画布；连续更新只接受最后一次提交。每帧使用同一 frame_index / valid_time。
- 视角、旋转、投影、图层开关、透明度及底图选择保持；选点跨帧和变量保留。更换案例或资料版本隔离状态，清空不适用请求。
- 历史详情的时间轴接入 VIS-01 的完整案例窗口，而不再仅限于所选事件节点。事件区域曲线和峰值仍沿用已发布科学结果；新增地图峰值读取 VIS-01，保留并列峰时空记录。
- 点击任意地图位置均可选择原始格点。Python 重新核验坐标与索引，返回点击位置、实际格点和距离；有风无浪不换点，域外不吸附并保留原选点。
- 新诊断资料出现时，已打开会话仍锁定原版本，显示显式切换按钮。历史来源 run_id 不一致时停止接入并提示，避免混版。
- pagehide 清理地图、ResizeObserver 和控制器；隐藏页面停止 playing 状态。播放时钟将在 VIS-04 实现，当前未创建播放计时器。
- 接入本地研究区域 Natural Earth 海岸线，支持手动切换；卫星/参考瓦片失败可回退。海岸线只覆盖已有研究域，不提供离线全球地理细节。

## 代码与接入范围

| 文件 | 职责 |
|---|---|
| assets/map/index.html | 持久实例、来源更新、最新帧提交、稳定视角、本地底图、点选标记和卸载 |
| assets/map/vis_protocol.js | 共享帧上下文、请求序号、最新请求和旧回应拒绝；不做科学计算 |
| src/member_c/vis_map.py | VIS-01 → 地图 payload，版本锁定、后端点选核验和只读交互 |
| src/member_c/vis_reader.py | 新增 map_axes / map_evidence，只返回已校验的坐标与几何副本 |
| src/member_c/history_page.py | 完整案例时间轴、新地图和点位坐标回显；保留已有峰值跳转 |
| src/member_c/forecast_map.py | 原单轮与指定时刻比较的稳定组件身份 |
| src/member_c/satellite_map.py | 兼容旧历史调用，补资料版本和稳定身份 |
| scripts/preview_vis_map.py | 独立预览全部 10 个历史窗和固定归档预报窗口 |

历史生产详情已启用新点选基础。现有生产预报继续使用其当前完整发布，地图生命周期和身份已改造；任意生产轮次的 VIS 诊断接入与统一面板在 VIS-07 完成。独立预览可查看已冻结的 forecast-2026110200，明确为固定归档资料，不冒充生产最新轮次。

三类峰值、点位完整诊断曲线与导出交互分别由 VIS-05/06/07 展开；风箭头和播放由 VIS-03/04 实现。本轮没有更改事件规则、阈值或既有固定时刻比较的含义。

## 协议约定

请求和回应绑定 session_id、dataset_version、manifest_sha256、case_id、cycle_id、frame_index、valid_time 和 request_id。request_id 使用会话内单调序号；组件重新加载会从后端已接受序号续接。

服务器检查身份、帧、合法数值、请求序号及原格点索引。回应给出 published_diagnostic_locator，指向已发布格点诊断。重复、迟到、旧帧、旧版本或伪造索引不会修改选点。

浏览器只接受当前上下文内最新 request_id 的回应；快速连点时旧查询不会覆盖新点。换帧会使旧帧请求失效。域外回应允许空索引，不移动原选点。峰值跳转仍根据已核验事件记录取时间，不信任客户端提交的科学数值。

## 验收证据

1. tests/test_vis_map.py、test_vis_reader.py、test_member_c_stage3_map.py 共 23 项通过：完整时间轴、坐标重选、缺浪不跳点、域外、错误身份/帧/索引、重复/迟到请求、稳定单轮与对比 key、发布结果读取及原预报地图回归。
2. tests/vis_map_lifecycle.cjs 用可控 MapLibre 替身执行实际前端源码。确认仅创建 1 个地图，56 次 source 更新；相机、透明度保持，旧帧提交被拒绝，离线回退，卸载只 remove 一次并 disconnect 一次，兼容缺少 payload_identity 的旧调用。
3. 历史统一入口 AppTest 进入事件详情成功，默认 INFA 提供完整 136 时次；切有效波高无异常。
4. 真实浏览器加载最终地图组件：切换变量、连续推进 6 帧，实例 ID 与视角不变；点击经后端核验，继续换到第 7 帧后格点保留；本地底图、源定位与实际画布可见。记录与截图位于 outputs/vis_02_audit/browser_evidence.json、map_browser.png。
5. 数值仍读取 VIS-01 run_id 6d18aeb9db9b6ef04e9770d0f2cca163f8baaebc733aaccd4bd7d3ec51dd8115，manifest SHA-256 为 8e31770a6481ad151d9d5b6072d49ea937ae9bac42797978166126102a582ae2。

自动回归记录：outputs/vis_02_audit/checks.json、unit_tests.log、lifecycle.json。浏览器证据与替身检查分别记录，替身结果不充当 WebGL 性能数据。

## 开销与限制

本机一次 Python 进程中，绑定并构建首个 MUIFA 地图 payload 约 198.57 ms；已缓存来源下 5 次 payload 构建中位 34.85 ms、均值 42.62 ms、范围 32.57–74.15 ms，全部原样本保留在 checks.json。

这些只衡量 Python 读取与 payload 构建，不含浏览器传输、渲染或播放暂停。200 ms 暂停、300 ms 缓存帧提交等预算仍需 VIS-04/08 的专门浏览器测量。旧生产预报 reader 的全发布绑定开销也未由该单案例测量代表。

## 复跑与启动

PowerShell，在项目根目录：

~~~powershell
.\.venv-wind\Scripts\python.exe -X utf8 scripts/check_vis_map.py
.\.venv-wind\Scripts\python.exe -m streamlit run src/member_c/app.py --server.address 127.0.0.1 --server.port 8501
~~~

历史分析 → 事件详情可使用新地图。独立验证历史与已归档预报：

~~~powershell
.\.venv-wind\Scripts\python.exe -m streamlit run scripts/preview_vis_map.py --server.address 127.0.0.1 --server.port 8513
~~~

打开 http://127.0.0.1:8513。用于本次验收的临时服务在交付前停止；使用时按以上命令启动。

代码、文档和证据冻结到 outputs/vis_02_audit/releases/vis-02-20261103-v1/，由 manifest.json 记录文件集合及 SHA-256。pre_change 保留本次改造前的入口参考。该快照用于复核，不等于 VIS-08 的完整运行分享包。

VIS-02 已完成。下一步 VIS-03 接入已发布 u10/v10 和有效性，验证方向、地图旋转、图例、疏密和比例尺。
