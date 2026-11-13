requirements:

离线包工具里的模式1/M、模式2/H 将升级兼容，对于导入的压缩包原本只有image_result_*.zip、accuracy_*.zip，添加识别一个 detail_*.zip。
detail_*.zip构成：
改detail_*.zip 内部由一个detail.json 和orig_images（原图文件夹）构成，
1.1原图文件夹放置的时各个类别的文件夹，类别文件夹里是具体的每一个点位推理时用的图片，比如
 orig_images/isolator_glkg/2a4121fff6a147199a85924ab7c17428.jpg
1.2 detail.json是一个 推理的日志信息，具体如下：
你可以把 `detail.json` 理解成：**一个按“算法类型 + 图片文件名”索引的异步识别结果字典**。它不是 `records` 数组，而是 `records` 对象；每个 key 对应一条识别记录，记录里同时保存了“请求参数、原始响应、规范化结果、目标框、日志”。

最小结构树：

```text
{
  "version": 1,
  "records": {
    "<algo_type>|<filename>.jpg": {
      "id": 355829,                  // 记录主键
      "request_id": "...",           // 请求主键
      "object_id": "my001443",       // 业务对象/点位 ID
      "algo_type": "all_qxsb",       // 具体算法类型
      "api_mode": "async",
      "image_url": "/image/...jpg",
      "req_ts": "...",
      "res_ts": "...",
      "res_count": 1,                // 结果数量
      "result_desc": "ok",
      "review_status": "",           // 审阅字段，通常为空
      "review_note": "",
      "reviewed_at": "",
      "point_name": "",              // 点位中文名，可能为空
      "req": { ... },                // 原始请求
      "res_raw": { ... },            // 算法服务原始响应
      "algo_log": "...",             // 原始算法日志
      "extra_data": "",
      "areas": [],                   // 规范化后的分析区域
      "marks": [],                   // 表盘标定点等
      "algo_points": [],
      "desc": "ok",
      "location": {},
      "results": [ ... ],            // 规范化后的识别结果
      "targets": [ ... ],            // 检测目标框
      "result_items": [ ... ],       // 分类/状态类算法的结构化命中项
      "result_text": "..."           // 给人看的汇总文本
    }
  }
}
```

### 1. `records` 的 key

格式是：

```text
<algo_type>|<图片文件名>
```

例如：

```text
"meter_sf6_qy|53cd0e2a89af443e995ee4d8bbad9391.jpg"
"switch_pgbhyb_mn|a049cb93e48e4c288d72e6c5fd50d23b.jpg"
"all_qxsb|b85c31e74d4947a585f463b4cd1d4f63.jpg"
```

注意：`records` 是字典，不是数组。遍历用：

```js
Object.values(data.records)
```

### 2. 一条 record 的通用字段

- `id`：记录主键。
- `request_id`：请求 ID。
- `object_id`：业务对象/点位 ID，例如 `my000005`。
- `algo_type`：具体算法类型，例如 `meter_sf6_qy`、`switch_pgbhyb_mn`、`all_qxsb`。
- `point_name`：点位中文名，可能为空。
- `req`：原始请求，里面有 `objectId`、`typeList`、`imageUrlList`、`parameter`、`imageRecogType` 等。
- `res_raw`：算法服务原始响应，里面有 `requestId`、`objectId`、`results`。
- `results`：规范化后的识别结果数组，通常最常用。
- `targets`：检测目标框数组，常用于看框和置信度。
- `result_items`：分类/状态类算法的结构化结果，比如压板“压板合”、灯“红灯亮”。
- `result_text`：文本汇总，例如 `"第1个目标:压板合"`、`"1.正常"`。
- `algo_log`：原始日志，追溯用，可能很长。
- `marks`：表盘类算法的标定点，例如 `{x,y,value}`。
- `areas`：分析区域多边形。
- `review_status` / `review_note` / `reviewed_at`：人工审阅字段，通常为空。

### 3. `results` 里的典型字段

```json
{
  "type": "meter_sf6_qy",
  "value": "0.47",
  "code": "2000",
  "desc": "SF6压力表读数识别: 0.47",
  "conf": 0.8857,
  "pos": [{"areas": [{"x": 555, "y": 478}, {"x": 613, "y": 513}]}],
  "state": null,
  "index": null
}
```

- `type`：算法类型。
- `value`：核心结果值。可能是数字字符串、JSON 字符串、方向码等。
- `code`：算法状态码，常见 `2000`，也有 `2002`，要结合 `desc`/`value` 判断。
- `desc`：结果描述。
- `conf`：置信度。
- `pos`：结果区域。

### 4. `targets` 和 `result_items` 的区别

`targets` 是“检测框”：

```json
{
  "idx": "1",
  "name": "正常",
  "conf": 1.0,
  "box": [[0,0],[640,0],[640,360],[0,360]],
  "box_normal": [],
  "side": ""
}
```

`result_items` 是“分类/状态命中项”，常见于 `switch_*`、`light_*`：

```json
{
  "label": "第1个目标",
  "value": "压板合",
  "code": "2",
  "conf": 1.0,
  "hit": true
}
```

`hit` 表示该目标是否命中当前要识别的目标项。

### 5. 不同 `algo_type` 的读取重点

- `all_qxsb`：外观/缺陷类，主要看 `results[0].desc`，常见 `"正常"`，`value: "0"`。
- `meter_*`：表计类，主要看 `results[0].value` 和 `desc`，如 `"0.47"`。
- `switch_pgbhyb_mn`：压板状态，主要看 `result_items[].value`，如 `"压板合"`、`"无压板"`。
- `switch_pgxnbs_p`：旋钮方向，主要看 `results[0].desc` 或 `value`，如 `"向上"`。
- `light_pgdzsd_mn`：指示灯状态，主要看 `result_items[].value`，如 `"红灯亮"`、`"灯灭"`。
- `isolator_glkg`：隔离开关状态，主要看 `results[0].desc`，如 `"合"`。
- `meter_digital_blqgl` / `meter_digital_xl_*`：数显/计数器，主要看 `results[0].value`。

### 6. 下一个 agent 最推荐的读取方式

优先用这些字段，不要一上来解析 `algo_log`：

```js
const recs = Object.values(data.records);

// 按对象 ID 找
recs.filter(r => r.object_id === "my000005");

// 按点位名找
recs.filter(r => r.point_name.includes("避雷器"));

// 按算法类型分组
recs.filter(r => r.algo_type === "meter_sf6_qy");

// 读核心结果
r.results?.[0]?.value
r.results?.[0]?.desc
r.result_items?.map(x => x.value)
r.result_text
```

一句话：**`records` 是索引字典，`object_id/point_name/algo_type` 是定位字段，`results/result_items/targets/result_text` 是结果字段，`req/res_raw/algo_log` 是追溯字段。**

内部类如：
{
  "object_id": "my000678",
  "algo_type": "switch_pgbhyb_mn",
  "point_name": "光伏执行站主机A柜实验压板",
  "image_url": "/image/task/273/2026/11/12/1/192.168.11.164_9_71e2a708-eedb-4976-8cae-e339232e62b3.jpg",
  "result_text": "第1个目标:压板合",
  "results": [
    {
      "type": "switch_pgbhyb_mn",
      "value": "{\"1\": \"2\"}",
      "code": "2000",
      "desc": "outer_rect",
      "conf": 1.0,
      "pos": [
        {
          "areas": [
            { "x": 512, "y": 572 },
            { "x": 641, "y": 894 }
          ]
        }
      ]
    }
  ],
  "result_items": [
    {
      "label": "第1个目标",
      "value": "压板合",
      "code": "2",
      "conf": 1.0,
      "hit": true
    }
  ],
  "targets": [
    {
      "idx": "1",
      "name": "压板合",
      "conf": 1.0,
      "box": [
        [512.0, 572.0],
        [641.0, 572.0],
        [641.0, 894.0],
        [512.0, 894.0]
      ],
      "box_normal": [],
      "side": ""
    }
  ]
}

我的要求是将标注工作深化：
在（model\Offline_Package_Organization-tag-0.0.12+python\interactive_mode.py）里右侧添加袖珍（非常小的组件）显示： 该点位的标定框位置信息和推理框位置信息重合程度（类似map@50）（从detail.json获取），目前只是起到显示作用。


If you have never read Document\AGENTS.md, you should read it first.