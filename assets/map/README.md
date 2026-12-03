# 本地海岸线图层

`ne_110m_land.geojson` 使用 Natural Earth 1:110m 全球陆地 v5.1.2，供全球视角和离线底图使用。[Natural Earth 全球陆地](https://www.naturalearthdata.com/downloads/110m-physical-vectors/110m-land/) · [源 GeoJSON](https://github.com/nvkelso/natural-earth-vector/blob/v5.1.2/geojson/ne_110m_land.geojson)

`natural_earth_50m_land_118E_132E_20N_34N.geojson` 由 [Natural Earth 50m land](https://www.naturalearthdata.com/downloads/50m-physical-vectors/) 的 [矢量 GeoJSON](https://github.com/nvkelso/natural-earth-vector/blob/master/geojson/ne_50m_land.geojson) 裁剪生成，供成员 C 页面离线绘制海岸线和陆地。

- 下载时源文件 SHA-256：`e874b27a51d146452be360cafb3cc50c86001074a67d534113e6534682f9826b`
- 裁剪范围：117.5°E—132.5°E、19.5°N—34.5°N
- 裁剪工具：Shapely `intersection(box(...))`；保留 38 个相交陆地要素
- 格点场来自各案例 `case_cube.nc`，不是海岸线数据；格点分辨率仍为 0.5°，不做近岸插值。

## 1:10m 近景瓦片

`ne_10m_tiles/3/{x}/{y}.mvt` 为 64 块离线 Web Mercator XYZ 矢量瓦片，共 1,809,804 字节。地图在近景按视口请求瓦片并重用 z=3 几何。各瓦片中的 `land` 为陆地面，`coastline` 为独立岸线，岸线不会沿陆地面的切片边缘描边。

| Natural Earth 源文件 | ZIP 内版本 | 下载文件 SHA-256 |
| --- | --- | --- |
| [ne_10m_land.zip](https://naturalearth.s3.amazonaws.com/10m_physical/ne_10m_land.zip) | 5.1.1 | `e547d749445eaa0964aba76738090ec88f5e63c4585122170f98c67a7ea922dc` |
| [ne_10m_coastline.zip](https://naturalearth.s3.amazonaws.com/10m_physical/ne_10m_coastline.zip) | 5.0.0-pre9 | `bfa04cdbcbef07ef90dfca1dabb48062eca29900a113df0f389303e255484017` |

版本以实际下载 ZIP 的 `VERSION.txt` 为准。岸线介绍页显示 4.1.0。[Natural Earth 陆地](https://www.naturalearthdata.com/downloads/10m-physical-vectors/10m-land/) · [Natural Earth 岸线](https://www.naturalearthdata.com/downloads/10m-physical-vectors/10m-coastline/)

生产瓦片时使用 pyshp 3.0.3 读取、Shapely 2.1.2 投影与裁剪、mapbox-vector-tile 2.2.0 编码。坐标限制在 Web Mercator 纬度范围内，按 512 像素瓦片保留 8 像素缓冲，以 8192 坐标范围量化。未另行简化源几何。所有瓦片重新解码，核对了两类图层和缓冲范围。解码后逐行比较了 0° 与 180° 接缝两侧，接缝上的岸线和陆地交集完全一致或相差 1 个瓦片量化单位。台湾近景瓦片为 `3/6/3.mvt`。

## 海陆风显示判定

`wind_land_mask.js` 用同一份 Natural Earth 1:10m 陆地源为风箭头和风速点选标记格点中心。判定使用 Shapely 2.1.2 的点与陆地多边形相交，含边界；180° 接缝同时检查东、西两侧。该掩膜是地图显示元数据。

- 纬度 −90° 至 90° 升序，经度 0° 至 359.5° 循环，间隔均为 0.5°。位序为 `纬度序号 × 720 + 经度序号`，每个字节从最低位到最高位，1 表示陆地。
- 32,490 字节经 Base64 嵌入本地脚本，解码内容 SHA-256 为 `e95a11ad2f0251ee5512eef1639a7afbc03e642ff8c53100619909e0b99e6857`。`WindLandMask.isLand(lon, lat)` 接受循环经度，非格点中心返回 `null`。

默认海上风模式在陆地面上遮盖风速色块，并按格点中心剔除陆地风箭头。风速点选同时检查点击位置和对应的原始格点中心。靠岸点击落在海上、对应格点中心落在陆地时，界面提示开启「显示陆地风」。该开关作用于地图展示与风速点选入口，格点数值、有效性和事件轮廓继续由发布数据提供。

## 扩域回放的格点显示

扩域回放从 2° 概览启动。地图缩放级别达到 4.5 时，按视野请求相交的 0.5° 原始格点，容量允许时另外预读四周 1°。单次请求最多含 12,000 个格点和 150 万个格点时次。覆盖范围外仍使用概览提示。

一次局部响应携带该窗口在同一资料版本下的全部回放时次、风速、波高、风向和掩膜。换帧和变量切换可复用窗口，平移超出缓存时按新视野请求。地图显示已提交的分辨率，细节请求失败时可继续使用 2° 概览。局部格点使用原值及原掩膜，事件范围继续读取对应时次的发布几何。

## 风浪事件地图首屏

新会话以最新已核验 IFS 预报的起报帧打开三维地球，显示 2° 风速概览。相机以约 4°/秒旋转。工具条可暂停、继续旋转或切换二维。地图操作、选择变量、选择事件和启动回放会停转。系统启用减少动态效果时，首屏显示静止地球。

选中事件时，镜头定位到已提交有效帧的事件范围。完整范围适配不足以触发 0.5° 显示时，镜头放大到该帧最大事件斑块的质心附近。
