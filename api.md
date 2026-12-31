# API 文档

Base URL: `http://<host>:<port>`

---

## 1. 查询单房间缓存

### 请求

`GET /fans`

### Query 参数

- `room_id`：房间号（整数）
- `uid`：主播 UID（整数）

> 约束：`room_id` 与 `uid` **必须且只能传一个**。

### 成功响应

`200 OK`

```json
{
  "code": 0,
  "msg": "ok",
  "uid": 1048135385,
  "room_id": 1820703922,
  "medal": {
    "1048135385": 12,
    "123456789": 3
  },
  "guard_level": {
    "1048135385": 2
  }
}
```

说明：
- `uid` 为主播 UID（即房间所属主播）。
- `room_id` 为命中的房间号。
- `medal` 的 key 为粉丝 UID（JSON 输出为字符串），value 为粉丝牌等级。
- `guard_level` 只返回 `guard_level` 为 `1`、`2`、`3` 的粉丝 UID，不返回等级为 `0` 的用户。
- 若所有用户的 `guard_level` 都为 `0`，直接返回 `"none"`。
- 若粉丝团缓存已恢复但舰长 Redis 键尚未建立，`guard_level` 返回 `null`。

### 失败响应

- `400 Bad Request`：参数同时为空或同时存在。

```json
{
  "detail": "room_id 和 uid 必须且只能传一个"
}
```

- `404 Not Found`：当前配置中找不到对应的房间号或主播 UID。已移除的房间即使仍有缓存也返回 404，无需清理 Redis。

```json
{
  "detail": "未找到该 room_id 对应的房间"
}
```

按主播 UID 查询时返回以下错误。

```json
{
  "detail": "未找到该 uid 对应的房间"
}
```

- `503 Service Unavailable`：房间已配置，但粉丝牌缓存尚未初始化。

```json
{
  "detail": "该房间粉丝牌缓存尚未初始化，请稍后重试"
}
```

---

## 2. 查询用户在所有缓存中的粉丝牌情况

### 请求

`GET /search?uid=<粉丝uid>`

### Query 参数

- `uid`：粉丝 UID（整数，必填）

### 成功响应

`200 OK`

```json
{
  "code": 0,
  "msg": "ok",
  "uid": 123456,
  "medal": {
    "小礼猫": 22,
    "酷萨": 21
  },
  "guard_level": {
    "小礼猫": 2
  }
}
```

说明：
- `medal` key 为 `rooms.json` 中配置的粉丝牌名称。
- 若目标 UID 在某些房间不存在粉丝牌，不会出现在 `medal` 中。
- 若目标 UID 在所有缓存中都不存在，`medal` 返回空对象 `{}`。
- `guard_level` 只包含非零舰长等级对应的粉丝牌；舰长缓存未初始化时返回 `null`，若所有相关房间的等级都为 `0` 则返回 `"none"`。

---

## 3. 查询去重粉丝团人数

`GET /fans/count` 返回四个整数。以下为示例数据。

```json
{
  "vr": 120,
  "psp": 80,
  "vup": 200,
  "total": 310
}
```

指定 `group` 时，响应体只有一个 JSON 数字。

| 请求 | 示例响应 |
| --- | ---: |
| `GET /fans/count?group=vr` | `120` |
| `GET /fans/count?group=psp` | `80` |
| `GET /fans/count?group=vup` | `200` |
| `GET /fans/count?group=total` | `310` |

按各房间粉丝牌缓存中的粉丝 UID 计数。同一人持有同组多张粉丝牌，在该组计一次。跨组持牌时，各组分别计一次，`total` 只计一次。`group: null` 的房间不参与统计。粉丝牌等级和舰长等级不影响人数。

- 某组仍有房间缺少粉丝牌缓存时，查询该组、总计或全部四项返回 `503`。已补齐的组可以单独查询。已初始化且无人持牌的组返回 `0`。
- 无效的 `group` 参数返回 `422`。

---

## 4. 轮询与缓存机制

- 服务启动后加载 `rooms.json`，再从 Redis 恢复已有房间缓存，并调度后台预热任务。
- 后台任务先尝试补齐缺少粉丝团或舰长缓存的房间，再轮询所有房间，每轮优先重试仍缺缓存的房间。
- 粉丝团使用 `bilifanscache:room:<room_id>:fans`，舰长使用独立的 `bilifanscache:room:<room_id>:guard_levels`。
- 去重人数保存在 `bilifanscache:fans:counts`，键前缀由 `REDIS_KEY_PREFIX` 指定。启动时按当前房间配置重建，只写入已完整的统计项。后续通过 Redis `MSET` 一次写入单房间的两份缓存和人数，成功后更新内存。分页失败时保留上次完整数据。
- 舰长缓存只持久化 `guard_level` 为 1/2/3 的用户，不持久化 0。
- Uvicorn 的 `Application startup complete` 不代表所有缺失房间已经预热完成；预热期间未初始化房间仍返回 `503`。
- 正常轮询所有房间：
  1. 按主播 UID 拉取分页粉丝牌数据；
  2. 按完整的房间数据更新粉丝团、舰长缓存和去重人数；
  3. 每次请求后等待 `REQUEST_INTERVAL_SECONDS`（默认 3 秒），确保请求级限频；
  4. 处理完全部房间后立即进入下一轮，不做分钟级额外等待。
