# robot

一个基于飞书开放平台的角色聊天机器人示例项目。

主程序是 `robot.py`。项目以文本对话为核心，支持角色设定、上下文记忆、主动消息，以及可选的联网搜索、图片理解、视频理解、语音识别和语音合成功能。

## Features

- 飞书长连接收发消息
- DeepSeek 文本对话
- 角色人格与上下文记忆
- 节日问候与空闲主动消息
- 可选的联网搜索
- 可选的图片 / 视频理解
- 可选的语音转文字与语音回传

## Requirements

- Python 3.10+
- 飞书开放平台应用
- DeepSeek API Key
- 如果要使用语音或视频能力，需要安装 `ffmpeg`

## Quick Start

### 1. 安装依赖

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. 配置环境变量

复制模板：

```powershell
Copy-Item .env.example .env
```

至少填写以下配置：

```env
FEISHU_APP_ID=YOUR_FEISHU_APP_ID
FEISHU_APP_SECRET=YOUR_FEISHU_APP_SECRET
DEEPSEEK_API_KEY=YOUR_DEEPSEEK_API_KEY
```

程序会自动读取项目根目录下的 `.env` 文件。

### 3. 运行

```powershell
python robot.py
```

## Configuration

### Required

```env
FEISHU_APP_ID=YOUR_FEISHU_APP_ID
FEISHU_APP_SECRET=YOUR_FEISHU_APP_SECRET
DEEPSEEK_API_KEY=YOUR_DEEPSEEK_API_KEY
```

### Optional

```env
INFINI_API_KEY=
SERPAPI_KEY=
INWORLD_API_KEY=
INWORLD_VOICE_ID=
INWORLD_MODEL=inworld-tts-1.5-mini
XUNFEI_APPID=
XUNFEI_API_KEY=
XUNFEI_API_SECRET=
DEFAULT_LOCATION=北京市
DEFAULT_LATITUDE=39.90
DEFAULT_LONGITUDE=116.40
```

可选配置的作用：

- `INFINI_API_KEY`：图片 / 视频理解
- `SERPAPI_KEY`：联网搜索
- `INWORLD_*`：语音合成
- `XUNFEI_*`：语音识别
- `DEFAULT_*`：默认天气位置

未配置可选项时，项目仍可运行基础文本对话。

## Feishu Setup

本项目使用飞书开放平台应用的长连接事件订阅方式。

你需要在飞书开放平台完成这些准备：

1. 创建企业自建应用
2. 获取 `App ID` 和 `App Secret`
3. 开启机器人能力
4. 配置消息事件订阅
5. 授予消息读取、消息发送、文件上传 / 下载等相关权限

代码中的事件入口是 `do_im_message_receive_v1`。

## Message Types

### Text

基础能力，默认可用。

### Image

需要 `INFINI_API_KEY`。

### Video

需要 `INFINI_API_KEY`，并且需要 `ffmpeg` 或项目根目录下的 `ffmpeg.exe`。

### Audio

语音识别需要 `XUNFEI_*`。

语音回传需要 `INWORLD_*`，并且需要 `ffmpeg` 或项目根目录下的 `ffmpeg.exe`。

## Commands

- `/start`
- `/memory`
- `/restart`
- `/search_on`
- `/search_off`
- `/test_care`

## Runtime Files

以下文件不会随仓库预置，会在运行过程中自动生成：

- `chat_logs.json`
- `master_ids.json`

## Project Structure

```text
robot/
├─ robot.py
├─ requirements.txt
├─ .env.example
├─ README.md
├─ LICENSE
└─ .gitignore
```

## Notes

- 这是一个“角色聊天机器人”项目，不是专门的答题助手。
- 如果你希望它更适合问答或做题，需要额外调整系统提示词和回复策略。
- 联网搜索、语音、图片、视频能力都依赖对应的第三方服务配置。

## License

This project is licensed under the MIT License. See [LICENSE](./LICENSE).
