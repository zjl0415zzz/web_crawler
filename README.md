# XHS 本地抓取脚本

自己电脑跑,零成本,结果存 CSV,直接 Excel 打开分析爆款。

## 一次性安装

**1. 安装 Python 3.10+ 和 Node.js**

- macOS: `brew install python node`
- Windows: 去 python.org 装 Python,nodejs.org 装 Node
- Linux: `sudo apt install python3 python3-pip nodejs`

**2. 装 Python + Node 依赖**

```bash
cd xhs-local
pip install -r requirements.txt
npm install              # 装 crypto-js,签名 JS 用
```

**3. 配置**

```bash
cp config.example.yaml config.yaml
# 用编辑器打开 config.yaml,把 cookies 和 search_queries 填上
```

cookie 取法:
1. 浏览器登录 https://www.xiaohongshu.com
2. 按 F12 打开 DevTools → Network 标签
3. 在页面随便点一下,在 Network 列表里找一个 `edith.xiaohongshu.com` 开头的请求
4. 点开 → Request Headers → 找到 `cookie:` 这一行,**完整复制冒号后面所有内容**
5. 粘贴到 config.yaml 的 `cookies:` 字段里(用引号包起来)

## 跑起来

```bash
python main.py
```

输出在 `output/` 目录:

```
output/
├── 2026-04-07_search_美食探店.csv
├── 2026-04-07_search_上海周末.csv
└── 2026-04-07_comments_美食探店.csv  (如果开了 get_comments)
```

每个 CSV 都可以用 Excel / Numbers 直接打开。

## 分析爆款

CSV 字段里有 `likes` / `collects` / `comments` / `shares`,Excel 排序就能看哪些笔记是爆款。

如果想用 Pandas:

```python
import pandas as pd
df = pd.read_csv('output/2026-04-07_search_美食探店.csv')
df['likes'] = pd.to_numeric(df['likes'], errors='coerce')
df.sort_values('likes', ascending=False).head(20)
```

## 模式

`config.yaml` 里 `mode` 字段:

- `search` —— 关键词搜索(用 `search_queries`)
- `user_notes` —— 抓某个用户主页的所有笔记(用 `start_urls`)
- `note_detail` —— 抓单条笔记详情(用 `start_urls`)
- `user_info` —— 抓用户基础信息(用 `start_urls`)

## 限速

代码里硬编码 30 req/min + 每次请求随机 1.5–3.5s 延迟。**不要去掉**,XHS 会风控。

## 故障排查

| 报错 | 可能原因 |
|---|---|
| `登录已过期` / `461` | cookie 失效 → 重新登录复制 |
| `IP存在风险` / `300012` | 你这台电脑 IP 被风控了 → 换网络(切手机热点试试),或者过几小时再试 |
| `Cannot find module 'crypto-js'` 之类 | Node 没装,或 PyExecJS 找不到 node →`node --version` 看一眼 |
| `ModuleNotFoundError` | 没跑 `pip install -r requirements.txt` |

## 文件结构

```
xhs-local/
├── main.py              # CLI 入口
├── xhs_api.py           # XHS API 封装
├── signing.py           # 签名(走 PyExecJS + Node)
├── data_parser.py       # 把 API 返回转成扁平 dict
├── static/
│   └── xhs_xs_xsc_56.js # 签名 JS,失效时换新版
├── config.example.yaml
├── config.yaml          # 你的配置(自己创建,别提交到 git)
├── requirements.txt
├── README.md
└── output/              # CSV 输出
```

签名 JS 哪天失效了(报"登录已过期"但 cookie 是新的),去 GitHub 找最近还在维护的 XHS 爬虫项目,把它的 JS 文件覆盖到 `static/xhs_xs_xsc_56.js` 即可。
