# VPS 观测后端（课程 Week 01–02 交付物）

部署在课程平台的组空间：

- 账号：`qinhongyan`
- 入口：`http://123.58.43.162/groups/qinhongyan/`
- 平台分组编号：`group03`（服务器内部编号，不能用作登录名）

## 为什么是纯标准库

平台**不会执行 `pip install`**，第三方依赖必须以适配 Linux / Python 3.12 的形式随包上传；
每组 `app`+`data`+`control` 合计只有 256 MiB。
因此本服务只用 Python 标准库（`http.server` + `sqlite3`），体积小、无 ABI 风险。

## 平台硬性约束（来自《各组自助发布使用说明》）

| 约束 | 我们的做法 |
|---|---|
| 必须监听 `0.0.0.0:$PORT`（平台设 `PORT=8000`） | `ThreadingHTTPServer(("0.0.0.0", PORT))` |
| 持久化数据放 `/data` | sqlite 库 `app.db` 写入 `/data`（本地测试用 `DATA_DIR` 覆盖） |
| 网关会剥掉 `/groups/<账号>/` 前缀 | 服务只看到 `/` 与 `/api/...` |
| 页面在子路径下 | HTML 内一律使用**相对路径**（`api/health`），禁止 `/api/...` |
| 所有请求经组认证（Basic） | 服务本身不实现登录；设备上传同样需带本组凭据 |
| 应用不能主动访问外网 | 服务不发起任何出站请求 |

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `api/health` | 服务状态、数据库、观测总数、运行时长 |
| POST | `api/observations` | 设备上传一条观测（JSON） |
| GET | `api/observations/latest[?device_id=]` | 最近一条观测（无数据返回 404 `no_data`） |
| GET | `api/observations?limit=N[&device_id=]` | 观测列表（limit 上限 200） |
| GET | `api/devices` | 按设备汇总 |
| POST | `api/requests` | 创建「采集一次」请求（Week 02 骨架） |
| GET | `api/requests/<request_id>` | 查询请求状态 |

### 上传观测的字段

```json
{
  "device_id": "esp32s3-eye-wk01",
  "source": "live",
  "record_id": "rec-1",
  "request_id": "req-1",
  "observed_ms": 123456,
  "time_quality": "device_relative",
  "payload": {"accel_x": 1.5, "accel_y": -2.0, "accel_z": 1002.0}
}
```

- `device_id`、`source` 必填；`payload` 必须是对象或数组（存为 JSON 文本）。
- **`observed_ms` 与 `received_ms` 分开**：接收时间不会覆盖观测时间，补传数据仍按原观测时间解释。
- 携带 `request_id` 的观测会把对应请求从 `submitted` 置为 `completed`（请求—回执—观测关联）。

## 部署步骤

```text
1. SFTP 上传 vps/server.py  ->  /workspace/app/server.py
2. 上传 /workspace/control/deploy.json：
   {"action":"stop","runtime":"python","entry":"server.py"}
3. 等 /status/status.json 变成 stopped
4. 上传 /workspace/control/deploy.json：
   {"action":"start","runtime":"python","entry":"server.py"}
5. 等状态变 running，然后访问 /groups/qinhongyan/api/health
```

> 更新前先 `stop`，不要边跑边覆盖文件；`deploy.json` 建议先写临时名再重命名，避免平台读到半个文件。

### 凭据处理（重要）

仓库内**不保存任何密码**。部署脚本通过以下方式取密码：

- 环境变量 `VPS_SECRET_FILE` 指向**仓库外**的密码文件（具体路径只存在于本机，不写入仓库），或
- 交互式输入（`getpass`，不回显、不落盘）

密码不会写入日志、不会提交、不会出现在任何仓库文件中。

## 本地测试

```powershell
python -m pytest vps/ -q
```

测试用临时 `DATA_DIR`，覆盖：健康检查、观测上传、观测/接收时间分离、
payload JSON 往返、按设备汇总、各类非法输入、请求生命周期、页面相对路径。
---

## 固件直连 VPS（2026-12-10 实装）

开发板不再依赖电脑中转，直接向本组 VPS 上报：

```
POST <base>/api/observations    每条真实采集（live / cadence）
POST <base>/api/device/status   每 10 s 一次状态心跳（uptime / 计数）
HTTP Basic 认证（组账号）
```

对应固件模块 `main/vps_uplink.c`（Kconfig 菜单 `Week 01/02 VPS Uplink`）：

| 配置项 | 说明 |
|---|---|
| `CONFIG_VPS_BASE_URL` | `http://<server>/groups/<account>`；**留空则整个上行关闭** |
| `CONFIG_VPS_USER` / `CONFIG_VPS_PASSWORD` | 组账号；**只写在本地 `sdkconfig`，该文件已被 gitignore** |
| `CONFIG_VPS_DEVICE_ID` | 上报的设备号 |
| `CONFIG_VPS_STATUS_INTERVAL_SEC` | 状态心跳间隔（默认 10 s） |

实现约束：

- 所有 HTTP 在**独立任务**里执行，调用方只入队，采集路径不会被网络阻塞；
- 队列满时丢弃并计数（`uplink_dropped`），**绝不阻塞**；
- 发送失败只记日志并计数，**不影响**板端观测、页面与既有功能；
- **不做 NVS 写入、不做分区操作**，不会破坏板端已有数据；
- Basic 认证头构造后立即清零缓冲区；密码不打印、不落盘（除 `sdkconfig`）。

> ⚠️ 密码会被编译进固件二进制。**不要把含凭据的 `build/` 产物或固件 bin 公开分享**；
> 仓库里只保留空的 Kconfig 默认值。

## 单页控制台与电脑执行端

页面（`vps/console.py`）**只访问本组 VPS**，不含任何 `127.0.0.1` 调用，
因此在任何设备、任何网络都能打开。必须在本机执行的语音/视觉由**指令队列**完成：

```
浏览器 → POST api/commands → VPS 入队
电脑执行端(service/vps_reporter.py) → 取指令 → 本地执行 → POST 结果
浏览器 → 轮询 api/commands/<id> → 显示结果
```

电脑执行端同时上报：视觉记录、语音任务、多源/18 周/交互快照。
密码同样来自仓库外的 `VPS_SECRET_FILE` 指向的文件。
