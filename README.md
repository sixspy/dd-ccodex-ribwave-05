# 江岸发射台（RibWave）

**所属领域**：系统与存储  
**子方向**：畸形字节流 · RDS/UECP 广播分组块

值机登录后，在 RDS 组投喂里推进四块分组，到分组预览核对校验，再看正式播出册、废组匣和发射功率板。

## 一键起

```bash
docker compose up -d --build
```

浏览器打开 http://127.0.0.1:15215  
工号 `rib01`，口令 `rib01`

台面六页：登录、RDS组投喂、分组预览、正式播出册、废组匣、发射功率板。

本机不打包镜像时：

```bash
pip install -r requirements.txt
set PYTHONPATH=backend
uvicorn ribwave.app:app --host 127.0.0.1 --port 15211
```

库文件默认在 `data/ribwave.sqlite`。容器里用 `RIBWAVE_DB=/data/ribwave.sqlite`。

## 接口

- `POST /api/studio/login` 工号和口令
- `GET /api/studio/me`
- `GET /api/studio/reels`
- `POST /api/studio/push` 带号、十六进制、备注
- `POST /api/studio/decode`
- `GET /api/studio/on-air`
- `GET /api/studio/scrap`
- `GET /api/studio/power`
- `GET /api/studio/clock-ledger` 时钟组节拍账（每个节目识别一条最新节拍）

## 时钟组翻零回绕

4A 时钟组块 2 低五位里的三位是字节流序号，满 7 翻回 0。翻零本身不算新节拍：
节拍账按日历分钟记，只有严格往前的报时才认领成功、写进播出册。认领失败的旧帧
整帧丢弃——播出册零增零改，废组匣不收，带轴时间线也不留新卡。认领是一条带条件
的 UPSERT，跑在 `BEGIN IMMEDIATE` 写事务里，两路编码器并发时只有一路能写成。
