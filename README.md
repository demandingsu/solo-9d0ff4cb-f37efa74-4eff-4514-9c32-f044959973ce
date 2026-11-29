# 电台口播补录剪接服务

把同一段口播的**原录**和最多 **3 版补录**按句拼回完整成片：在成片采样点上限内，
自动选出**换版次数最少**的剪法，输出成片 WAV 和逐段清单；无解时说明原因、不生成成片。

## 运行

### Docker Compose（推荐）

```bash
docker compose up --build
# 服务监听 http://localhost:8000 ，交互式文档在 http://localhost:8000/docs
```

任务产物（meta / manifest / 成片 WAV）持久化在命名卷 `splicer-data`（容器内 `/data/jobs`）。
启动后打开 <http://localhost:8000/docs>，用 `POST /jobs` 上传 spec 与各版 WAV，再用
`GET /jobs/{job_id}/audio` 取回成片。

### 本地开发

```bash
pip install -r requirements-dev.txt
uvicorn app.main:app --reload          # 服务
pytest                                 # 自测（26 个用例）
```

## 概念模型

- 全片共 **S 句**，按原句序编号 `0..S-1`，S 由原录句界推出。
- **句界 i**（`1 <= i <= S-1`）指第 i-1 句与第 i 句之间的切点。
- 每句从某一版录音中取材；只有在**可换版句界**处，相邻两句才允许取不同版本。
- **换版次数** = 相邻两句版本不同的句界数量。
- 目标：成片总采样点 ≤ 上限的前提下，换版次数最少；并列时取成片更短者
  （更贴合节目空档）。版本枚举顺序固定（original 在前），结果确定。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/jobs` | 提交剪接任务（multipart），同步求解，201 返回任务结果 |
| GET | `/jobs` | 任务列表 |
| GET | `/jobs/{job_id}` | 任务状态 + 清单（manifest） |
| GET | `/jobs/{job_id}/audio` | 取回成片 WAV（任务失败时 409） |
| GET | `/healthz` | 健康检查 |

`POST /jobs` 表单字段：

- `spec`：剪接规格 JSON 字符串（见下）
- `original`：原录 WAV（必须，覆盖全部句子）
- `pickup_1` / `pickup_2` / `pickup_3`：补录 WAV（可选，须与 spec 中的版本一一对应）

所有 WAV 必须是**同采样率的 16 位单声道 PCM**；否则 422。

### spec JSON

```json
{
  "max_output_samples": 48000,
  "switchable_boundaries": [2, 4, 5],
  "sentence_constraints": [
    {"sentence": 3, "version": "any_pickup"},
    {"sentence": 0, "version": "original"}
  ],
  "versions": {
    "original": {"first_sentence": 0, "boundaries": [0, 8000, 16000, 24000, 32000, 40000, 48000]},
    "pickup_1": {"first_sentence": 2, "boundaries": [0, 7200, 14400]},
    "pickup_2": {"first_sentence": 4, "boundaries": [0, 7680]}
  }
}
```

- `versions.<id>.boundaries`：该版本内的句界采样点，`句数+1` 个、严格递增；
  第 j 段 `[boundaries[j], boundaries[j+1])` 对应全片第 `first_sentence + j` 句。
  原录必须 `first_sentence = 0`（覆盖全部句子）；补录可只覆盖连续若干句。
- `switchable_boundaries`：允许换版的句界（1..S-1）。
- `sentence_constraints[].version`：`original` / `pickup_k` / `any_pickup`（任意补录）。
- `max_output_samples`：成片采样点总数上限。

### 响应

成功（`status: "done"`）时 `manifest` 逐段对应取材录音、源采样区间、成片采样区间：

```json
{
  "job_id": "eab045934e8e",
  "status": "done",
  "manifest": {
    "sample_rate": 16000,
    "switch_count": 2,
    "total_output_samples": 46400,
    "max_output_samples": 48000,
    "segments": [
      {"sentence_index": 2, "source_version": "pickup_1",
       "source_start_sample": 0, "source_end_sample": 7200,
       "output_start_sample": 16000, "output_end_sample": 23200}
    ]
  },
  "links": {"self": "/jobs/eab045934e8e", "audio": "/jobs/eab045934e8e/audio"}
}
```

无解时 `status: "failed"`，`error` 说明原因，**不生成成片**（取成片返回 409）：

| code | 含义 |
|---|---|
| `uncovered_sentence` | 某句没有任何可用版本（覆盖不足或约束过严） |
| `locked_run_no_common_version` | 不可换版的连续句段没有共同版本 |
| `exceeds_cap` | 结构可行，但最短可行成片仍超上限（附最短可行长度） |

输入本身不合法（WAV 格式、采样率不一致、句界越界、spec 与文件不对应等）直接 422，不建任务。

剪接阶段若发现**被选中的句段**在源 WAV 里读不够采样点（上传被截断、文件头声明的长度大于
实际数据），同样 422，code 为 `short_source_read`，`details` 给出文件名、版本、源区间、
应有/实读采样数；整单退回，不创建任务，也不发布成片或清单。

## 演示（/docs 或 curl）

```bash
# 1. 生成分演示音频：6 句原录 + 两版补录 + spec.json
python3 examples/make_demo_wavs.py -o demo-output

# 2. 提交任务（也可在 http://localhost:8000/docs 的 POST /jobs 里上传同样内容）
cd demo-output
JOB=$(curl -s -F "spec=$(cat spec.json)" \
  -F "original=@original.wav" -F "pickup_1=@pickup_1.wav" -F "pickup_2=@pickup_2.wav" \
  http://localhost:8000/jobs | python3 -c "import sys,json;print(json.load(sys.stdin)['job_id'])")

# 3. 查看清单、取回成片
curl -s http://localhost:8000/jobs/$JOB
curl -s -o cut.wav http://localhost:8000/jobs/$JOB/audio
```

## 实现说明

- `app/audio.py`：标准库 `wave` 只解析文件头并校验格式（仅支持未压缩 16 位单声道 PCM）；
  剪接时用 `WavSource.copy_range` 定位到句段起点、按固定 64 KiB 块读到成片，
  不再把整份 PCM 读入内存。读不够时抛 `ShortSourceReadError`。
- `app/main.py`（写片）：成片先写入任务目录下的 `.output.wav.part`，逐句块写；
  全部帧写满后原子改名为 `output.wav`，再写清单与 meta。中途任何失败都会删除临时文件
  与任务目录，因此不会出现「有清单没成片」或半截 WAV。
- `app/solver.py`：先校验 spec 与音频元数据对齐（句界不越界、约束可解析等）；
  求解用按句动态规划，每个 (句, 版本) 状态维护 `(换版次数, 成片长度)` 的 Pareto 前沿，
  长度只增不减，超上限条目直接剪枝；版本数 ≤ 4，前沿规模很小。
  无解分三类前置判定：逐句覆盖检查 → 不可换版句段共同版本检查 → 上限检查
  （附「最短可行成片长度」，按句段独立取最短共同版本求和）。
- `app/main.py`：FastAPI 路由；任务同步求解，产物落盘（`JOB_DIR`，默认 `./data/jobs`），
  重启后仍可查询/取回。上传的 WAV 由 Starlette 在超过 1 MiB 时自动落到磁盘临时文件，
  应用只读其文件头，随后按解读取区间。
- `app/storage.py`：任务目录 `meta.json` / `manifest.json` / `output.wav`（临时文件
  `.output.wav.part` 只在写片过程中存在）。

## 实测记录（本环境）

- `pytest`：**26 个用例全部通过**（原 23 个 + 3 个流式回归）：可行/约束/上限/三类无解/
  输入校验/任务取回，逐采样点核对成片与清单区间；新增长录音逐采样点核对、
  不同块大小结果逐字节一致、短读整单退回且不留产物。
- 与原实现差分（同一批 63 个用例、旧包 `/tmp/oldpkg` vs 新实现）：
  状态码、manifest（含全部区间与坐标）、成片 WAV 的 SHA-256 **63/63 完全一致**；
  另测 12 个边界输入，合法输入行为一致，被截断输入按新规则 422。
- 长录音内存实测（真 uvicorn，测量服务进程 `/proc/<pid>/status`）：

  | 输入 | 输入大小 | 成片 | 耗时 | 进程 RSS 增长 |
  |---|---|---|---|---|
  | 4 句 | 460 MB | 460 MB | 7.8 s | +1.9 MiB |
  | 4 句 | 2.6 GB | 2.6 GB | 50.8 s | ≈0 |
  | **1 句** | 2.6 GB | 2.6 GB | 48.4 s | +0.4 MiB |

  单句 2.6 GB 与 4 句 2.6 GB 的峰值一致，说明额外内存不随上传总量、单句长度或成片长度增长
  （缓冲固定为 `CHUNK_FRAMES = 32768` 帧 = 64 KiB）。
- 短读实测：选中的末句截掉 20 帧 → 422 `short_source_read`（应有 130 / 实读 110），
  任务目录为空；选中的**中间句**截断同样 422，且块大小取 1 / 7 / 10000 时一致。
- 本地 uvicorn + curl 实测：
  - 演示任务（6 句、句 3 约束 any_pickup、上限 48000）→ 2 次换版、成片 46400 采样点
    （92844 字节 = 44 + 46400×2），清单区间正确，取回 WAV 为 16kHz/16bit/单声道；
  - `GET /docs` 200，Swagger UI 可用。
- **本环境没有 Docker/Podman 可执行文件，也没有 Docker 守护进程或 socket**，
  因此 `docker compose up --build` 未能在本机实际执行；Dockerfile/compose 未改动，
  本地以同一 `requirements.txt` 依赖集跑通全流程。交付前需在有 Docker 的机器上补跑一次。

## 余项（未做/后续）

- 接缝处未做交叉淡化/防爆音处理，未做各版电平与响度匹配（拼接可能可闻）。
- 同步求解：超长音频或大并发时建议改异步任务队列。
- 无上传大小限制、无鉴权、无任务过期清理（`JOB_DIR` 会持续增长）。
- 上传本身仍要落一遍磁盘临时文件（Starlette 机制）；服务端额外**内存**是恒定的，
  但**磁盘**峰值约为「各版上传之和 + 成片」。
- 短读只在剪接读取实际发生时发现；理论上若 `wave` 在文件头阶段已能判定越界，仍按原来的
  `invalid_plan` 422 报出。
- 仅支持 stdlib `wave` 可解析的 PCM WAV（不支持 IEEE float / 扩展格式块）。
- 换版只能发生在句界；不支持句内切点。
