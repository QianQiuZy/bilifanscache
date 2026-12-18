# bilifanscache

面向 B 站直播粉丝牌的轻量缓存服务。

服务启动后会持续轮询 `rooms.json` 中配置的所有主播 UID，拉取粉丝牌分页数据并写入 Redis（默认 DB1）与进程内缓存；同时提供按房间、按主播以及按用户维度的查询接口。

## 特性

- **全量轮询**：持续遍历 `rooms.json` 内全部房间，不再按分钟级批次等待。
- **固定频率**：每次请求 B 站接口后默认等待 3 秒，再发起下一次请求。
- **多维查询**：
  - `GET /fans?room_id=`：按房间查询缓存。
  - `GET /fans?uid=`：按主播 UID 查询缓存。
  - `GET /fans/count` 按粉丝 UID 去重，返回 VR、PSP、VUP 和跨组总人数。加 `?group=total` 可只取总人数。
  - `GET /search?uid=`：查询某个粉丝 UID 在所有缓存中的粉丝牌等级分布。
- **结构化返回**：`/fans` 返回 `code/msg/uid/room_id/medal/guard_level`，便于客户端统一处理。
- **重启可恢复**：服务启动时会先从 Redis 预热缓存，减少冷启动空窗。

## 快速开始

### 1. 准备环境变量

```bash
cp .env.example .env
```

按需修改 `.env`（至少填写 `SESSDATA`）。

Redis 默认配置如下（可在 `.env` 覆盖）：

- `REDIS_HOST=127.0.0.1`
- `REDIS_PORT=6379`
- `REDIS_DB=1`（按需避开 DB0）
- `REDIS_PASSWORD=`（默认空密码）
- `REDIS_KEY_PREFIX=bilifanscache`

### 2. 准备 rooms.json

`rooms.json` 格式如下：

```json
{
  "1820703922": {
    "uid": 1048135385,
    "name": "花礼Harei",
    "group": "vr",
    "medal": "小礼猫"
  }
}
```

字段说明：
- 顶层 key：`room_id`（字符串形式，程序内会转为整数）。
- `uid`：主播 UID（用于请求 B 站粉丝牌接口）。
- `name`：主播名称（元数据，不参与接口计算）。
- `group` 为必填所属分组，取值为 `"vr"`、`"psp"`、`"vup"`。填 `null` 时保留房间查询和用户搜索，排除在分组与总计之外。
- `medal`：粉丝牌名称（`/search` 的展示 key）。

分组按 `VR_douchong/config/` 下的 `rooms.json`、`psp_rooms.json`、`vup_rooms.json` 核对，运行时只读取本项目的配置。升级时请同步更新自定义的 `ROOMS_JSON_PATH` 文件。

### 3. 启动服务

```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

## 接口文档

详见 [`api.md`](./api.md)。

## 运行机制说明

- 启动时读取 `rooms.json`，构建 `room_id -> 主播信息` 与 `uid -> room_id` 映射。
- 启动时先从 Redis 加载已有缓存到内存。
- Redis 中没有缓存的房间会由后台任务优先完成首次抓取，并写入内存与 Redis。
- 粉丝团缓存与舰长缓存使用独立 Redis 键；舰长只保存非 0 的 `guard_level`（1/2/3）。
- 启动时按当前分组从房间缓存重建去重人数。之后每次刷新只更新该房间增减的粉丝 UID，人数与房间数据一同写入 Redis。查询直接读取内存中的人数。
- 后台任务先尝试补齐缺失房间，再持续轮询全部房间。每轮优先重试缺失房间，单个房间分页失败时保留上次完整数据。
- 缺失房间补齐期间，尚未初始化的房间请求会返回 `503`。
- 舰长 Redis 键尚未建立时返回 `guard_level: null`；只返回非 0 的舰长用户，若所有用户的 `guard_level` 都为 0 则返回 `"none"`。

## 注意事项

- 同一 Redis 键前缀使用一个轮询进程（Uvicorn 单 worker），避免多个进程按各自的房间缓存覆盖人数。
- 需提供有效的 `SESSDATA`，否则会导致 B 站接口返回异常。
- Redis 需可用，否则服务启动会失败（防止进入无持久化运行状态）。
- `rooms.json` 若在运行中变更，需重启服务使配置重新加载。

## 本地测试

在已有运行依赖的环境中安装 `httpx` 后，执行 `python -m unittest -v`。测试使用模拟数据，无需连接 B 站或 Redis。
