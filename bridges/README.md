# Windows MiniQMT / 国信 iQuant 实盘桥接部署指南

> **给新手的结论**：同花顺 App 本身**没有**官方个人下单 API；想做到真正「全自动无人盯盘」，最稳的路线是：
> - **当下立刻能用（¥1,000 小资金阶段）**：在 Stock Pilot 的「**🤖 自动交易托管**」里用 **大同证券（ETF免5）** 费率跑通模拟托管 + 一键复制「**同花顺云条件单参数卡**」填进手机 App（云端托管，关机/上班也能自动止盈止损和低吸）。
> - **未来升级全自动实盘（有 Windows 电脑即可）**：联系 **大同证券**（门槛相对更低，问客户经理申请「QMT 极速策略量化交易系统」）或 **国信证券**（标准 50 万可谈「iQuant / QMT 实盘量化权限」），开通后把本目录下的 [qmt_bridge_server.py](./qmt_bridge_server.py) 放到 Windows 电脑上运行。

---

## 第一步：在 Windows 电脑启动桥接服务（默认安全演练模式）

1. 在 Windows 电脑打开命令行，把 `qmt_bridge_server.py` 拷过去（不需要额外安装 Flask/FastAPI，纯 Python 标准库即可跑演练模式）。
2. 先用 **`--dry-run` 演练模式（默认，绝不真实下单）** 启动：

```powershell
python qmt_bridge_server.py --host 0.0.0.0 --port 18088 --token my-secret-token-2026 --max-order-yuan 2000
```

> **远程安全建议**：不要把 18088 端口暴露到公网！Mac 和 Windows 同时装上 **Tailscale**（免费组网）或仅在家里局域网内互通，用内网 IP（例如 `http://100.x.y.z:18088`）连接。

---

## 第二步：在 Mac 的 Stock Pilot 连接并测试

1. 打开 Stock Pilot → **② 持仓/交易与托管** → **🤖 自动交易托管** → 展开底部「Windows QMT / iQuant 全自动升级路线」。
2. 填入：
   - **桥接地址**：`http://你的Windows内网或TailscaleIP:18088`
   - **鉴权 Token**：`my-secret-token-2026`
3. 点击「测试桥接连通性」，看到 `桥接网关连通成功（DRY-RUN 演练模式）` 即完成联调！

---

## 第三步：正式开启实盘（务必等演练至少 1~2 周且熟悉风控后再做！）

1. 在 Windows 电脑登录 **大同证券 MiniQMT**（极简模式）或 **国信证券 iQuant**。
2. 找到安装目录下的 `userdata_mini` 文件夹路径（例如 `D:\大同QMT\userdata_mini`）。
3. 确保 Python 环境已能 `import xtquant`（券商 QMT 自带 Python 或安装对应 `xtquant` 包）。
4. 加 `--live` 参数启动（**桥接端还自带 `--max-order-yuan` 二次风控锁**）：

```powershell
python qmt_bridge_server.py --live --host 0.0.0.0 --port 18088 --token my-secret-token-2026 --qmt-path "D:\大同QMT\userdata_mini" --account 你的资金账号 --max-order-yuan 2000
```

5. 在 Stock Pilot 侧将交易引擎切换为 **「QMT 桥接实盘」**。所有委托在发往 Windows 前仍会强制经过 Mac 端的 **5 道硬风控保险丝**，急停开关随时可一键锁死。
