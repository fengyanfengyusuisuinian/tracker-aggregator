<div align="center">
<h1>Tracker订阅聚合</h1>
<p>tracker规则订阅器，整合不同来源的规则，帮助你快速构建属于自己的规则集~</p>
<h4>
<a href="#a">项目说明</a>
<span> · </span>
<a href="#c">规则订阅</a>
<span> · </span>
<a href="#d">问题反馈</a>
</h4>
</div>

[English](README_en.md) | 中文

<h2 id="a">📔 项目说明</h2>
Tracker aggregator Subscriber 是一个用于聚合和管理 BitTorrent Tracker 列表的工具。该项目受 <a href="https://github.com/fordes123/ad-filters-subscribe">fordes123的广告过滤规则订阅器</a> 启发，经过优化和重构。

#### **功能**
- 自动抓取多个 Tracker 源
- URL 规范化与去重（协议/主机转小写、去掉 http 的 :80 和 https 的 :443 等默认端口、空路径补 `/`）
- 可用性探测（结果取决于 GitHub Actions 运行环境的网络）：
  - `http/https`：发送真实 BitTorrent announce 请求，解析 bencode 响应；返回 `failure reason` 或非 bencode 内容视为不可用
  - `udp`：发送 BEP 15 connect 请求并校验响应
  - `ws/wss`：完成 WebSocket Upgrade 握手
  - 其他协议（`ltseed`、`bcudp`、`bchttp`、`bchttps`、`dht`、`ptp`、`ftp`、`btsp`、`btih`）：无法用通用协议主动探测，单独输出，不计入可用列表
- 记录不可用 Tracker 及失败原因到 `TrackerServer/trackers_failed.txt`
- 记录无法主动探测的协议到 `TrackerServer/trackers_unverified.txt`
- 记录无法访问的源到 `TrackerServer/sources_failed.txt`
- 支持 GitHub Actions 自动更新

#### **Github Action**
1. Fork 本项目
2. 自定义规则订阅（可选）
   - 修改 tracker 源文件：`sources.list`
   - 修改工作流配置：`.github/workflows/sync.yml`
3. 确保仓库写权限：`Settings` → `Actions` → `General` → `Workflow permissions` 选择 `Read and write permissions`
4. 打开 `Github Action` 页面，选中左侧 `Sync Tracker`，点击 `Run workflow` 手动运行一次，之后会按定时任务自动执行
5. 执行完成后规则将生成在默认分支（通常为 `main`）的 `TrackerServer/` 目录

<details>
<summary>点击查看上游规则</summary>
<ul>
<li><a href="https://newtrackon.com/api/all">newtrackon.com/api/all</a></li>
<li><a href="https://trackerslist.com/all.txt">trackerslist.com/all.txt</a></li>
<li><a href="https://newtrackon.com/api/stable">newtrackon.com/api/stable</a></li>
<li><a href="https://at.raxianch.moe/AT_all.txt">at.raxianch.moe/AT_all.txt</a></li>
<li><a href="https://gcore.jsdelivr.net/gh/XIU2/TrackersListCollection/all.txt">gcore.jsdelivr.net/gh/XIU2/TrackersListCollection/all.txt</a></li>
<li><a href="https://cdn.jsdelivr.net/gh/ngosang/trackerslist/trackers_best.txt">cdn.jsdelivr.net/gh/ngosang/trackerslist/trackers_best.txt</a></li>
<li><a href="https://cf.trackerslist.com/all.txt">cf.trackerslist.com/all.txt</a></li>
<li><a href="https://cdn.jsdelivr.net/gh/ngosang/trackerslist@master/trackers_all.txt">cdn.jsdelivr.net/gh/ngosang/trackerslist@master/trackers_all.txt</a></li>
<li><a href="https://raw.githubusercontent.com/1265578519/OpenTracker/master/tracker.txt">raw.githubusercontent.com/1265578519/OpenTracker/master/tracker.txt</a></li>
<li><a href="https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_all.txt">raw.githubusercontent.com/ngosang/trackerslist/master/trackers_all.txt</a></li>
<li><a href="https://raw.githubusercontent.com/DeSireFire/animeTrackerList/master/AT_all.txt">raw.githubusercontent.com/DeSireFire/animeTrackerList/master/AT_all.txt</a></li>
<li><a href="https://down.adysec.com/trackers_best.txt">down.adysec.com/trackers_best.txt</a>（<a href="https://github.com/adysec/tracker">项目地址</a>）</li>
</ul>
</details>

<h2 id="c">🎯 规则订阅</h2>

| 文件 | 说明 | github |
| ---- | ---- | ---- |
| `TrackerServer/tracker.txt` | 通过探测的可用列表（已排序，与 `trackers_alive.txt` 内容相同） | [link](https://github.com/fengyanfengyusuisuinian/tracker-aggregator/blob/main/TrackerServer/tracker.txt) |
| `TrackerServer/trackers_alive.txt` | 通过探测的可用列表 | [link](https://github.com/fengyanfengyusuisuinian/tracker-aggregator/blob/main/TrackerServer/trackers_alive.txt) |
| `TrackerServer/trackers_merged.txt` | 合并、规范化、去重后的完整列表（未探测） | [link](https://github.com/fengyanfengyusuisuinian/tracker-aggregator/blob/main/TrackerServer/trackers_merged.txt) |
| `TrackerServer/trackers_failed.txt` | 探测失败及非法条目（`URL \| 原因`） | [link](https://github.com/fengyanfengyusuisuinian/tracker-aggregator/blob/main/TrackerServer/trackers_failed.txt) |
| `TrackerServer/trackers_unverified.txt` | 无法主动探测协议的条目 | [link](https://github.com/fengyanfengyusuisuinian/tracker-aggregator/blob/main/TrackerServer/trackers_unverified.txt) |
| `TrackerServer/sources_failed.txt` | 数据源拉取失败记录 | [link](https://github.com/fengyanfengyusuisuinian/tracker-aggregator/blob/main/TrackerServer/sources_failed.txt) |
| `TrackerServer/bad_tracker.txt` | 兼容旧版的数据源拉取失败记录（同 `sources_failed.txt`） | [link](https://github.com/fengyanfengyusuisuinian/tracker-aggregator/blob/main/TrackerServer/bad_tracker.txt) |

<h2 id="d">💬 问题反馈</h2>
<a href="https://github.com/fengyanfengyusuisuinian/tracker-aggregator/issues">issues</a>
