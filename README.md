# LinkedIn Jobs Scraper

这个工具会抓取 LinkedIn 公开职位搜索页中的 `Data Scientist` 和 `Data Analyst` 岗位，并只保留页面中标记为当天的职位。现在也支持把结果自动推送到 Telegram。

## 功能

- 默认抓取 `Data Scientist` 和 `Data Analyst`
- 默认使用 LinkedIn 的过去 24 小时过滤
- 再按 `datetime=YYYY-MM-DD` 严格筛选目标日期
- 默认开启职位名称严格匹配，尽量排除不相关职位
- 导出 `CSV` 和 `JSON`
- 支持 Telegram 自动推送
- 附带双击可运行的 `BAT` 文件
- 附带 `PowerShell` 脚本，方便配置 Windows 计划任务

## 安装

```powershell
python -m pip install -r requirements.txt
```

## 双击运行

直接双击：

```text
run_linkedin_jobs.bat
```

## Telegram 配置

1. 把 `config.env.example` 复制一份并改名成 `config.env`
2. 填入你的 Telegram 机器人配置

```text
TELEGRAM_BOT_TOKEN=你的_bot_token
TELEGRAM_CHAT_ID=你的_chat_id
OPENAI_API_KEY=你的_openai_api_key
```

如果没有配置这两个值，脚本会继续抓取职位，但会跳过 Telegram 推送。

## Telegram Bot Commands

- `job` or `/job`: 抓取并分页发送 LinkedIn 职位
- `indeed` or `/indeed`: 返回 Indeed 最近 24 小时搜索链接
- 任意自然语言请求：机器人会先生成本机执行计划
- `/pending`: 查看待确认计划
- `/confirm <id>`: 执行某个待确认计划
- `/cancel <id>`: 取消某个待确认计划

### 怎么拿到 Bot Token

1. 打开 Telegram，搜索 `@BotFather`
2. 发送 `/newbot`
3. 按提示给机器人起名字
4. 再给它设置一个唯一用户名，必须以 `bot` 结尾
5. BotFather 会返回一串 `123456:ABC...` 这种格式的 token
6. 把它填进 `config.env` 的 `TELEGRAM_BOT_TOKEN=`

### 怎么拿到 Chat ID

1. 在 Telegram 里打开你刚创建的机器人
2. 点击 `Start`，再随便发一条消息，比如 `hi`
3. 双击运行 `get_telegram_chat_id.bat`
4. 程序会把最近聊天里的 `chat_id` 打印出来
5. 把你自己的那个 `chat_id` 填进 `config.env` 的 `TELEGRAM_CHAT_ID=`

## 命令行运行

```powershell
python .\linkedin_jobs_scraper.py
```

指定地点：

```powershell
python .\linkedin_jobs_scraper.py --location "New York, United States"
```

指定日期：

```powershell
python .\linkedin_jobs_scraper.py --date 2026-04-13
```

关闭标题严格匹配：

```powershell
python .\linkedin_jobs_scraper.py --no-strict-title-match
```

关闭 Telegram 推送：

```powershell
python .\linkedin_jobs_scraper.py --no-send-telegram
```

## 输出

结果会写到 `output/` 目录，例如：

- `linkedin_jobs_2026-04-13_150000.csv`
- `linkedin_jobs_2026-04-13_150000.json`

字段包括：

- `keyword`
- `title`
- `company`
- `location`
- `listed_text`
- `listed_date`
- `url`
- `job_id`

## Windows 定时执行

你可以先手动运行：

```powershell
.\run_daily.ps1
```

如果要自动化，打开任务计划程序，新建一个每日任务，程序填：

```text
powershell.exe
```

参数填：

```text
-ExecutionPolicy Bypass -File "C:\Users\Jesse\Documents\New project\run_daily.ps1"
```

## 注意事项

- 这个工具使用的是 LinkedIn 公开职位搜索页面，不需要先登录
- LinkedIn 页面结构可能变化，后续如果抓不到数据，通常需要更新选择器
- 高频抓取可能触发限流，建议低频运行，例如每天 1 到 4 次
- 自动抓取第三方网站可能受对方服务条款限制，正式长期使用前建议你自行确认合规性
