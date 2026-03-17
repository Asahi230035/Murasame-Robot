"""公开版飞书角色机器人主程序。

原仓库中的密钥、OpenID、聊天记录和会话 ID 已移除。
运行前请按 README 配置环境变量。
"""

import base64
import hashlib
import hmac
import json
import os
import random
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from datetime import datetime

import requests

# ===== 飞书相关依赖 =====
import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateFileRequest,
    CreateFileRequestBody,
    CreateMessageRequest,
    CreateMessageRequestBody,
    GetMessageResourceRequest,
    P2ImMessageReceiveV1,
)

user_memories = {}



# ========== ANSI 颜色定义 ==========
COLOR_PURPLE = '\033[95m'
COLOR_BLUE = '\033[94m'
COLOR_GREEN = '\033[92m'
COLOR_YELLOW = '\033[93m'
COLOR_RED = '\033[91m'
COLOR_CYAN = '\033[96m'
COLOR_RESET = '\033[0m'

# ========== 配置读取 ==========
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(PROJECT_ROOT, ".env")


def load_dotenv_file(path):
    """读取简单的 .env 文件，避免额外引入依赖。"""
    if not os.path.exists(path):
        return

    with open(path, "r", encoding="utf-8") as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue

            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv_file(ENV_FILE)


def read_env(name, default=""):
    value = os.getenv(name, default)
    return value.strip() if isinstance(value, str) else value


def read_env_float(name, default):
    try:
        return float(read_env(name, str(default)))
    except ValueError:
        return float(default)


def is_configured(value):
    return bool(value) and not str(value).startswith("YOUR_")


def get_ffmpeg_command():
    """优先使用项目根目录的 ffmpeg.exe，否则回退到 PATH 中的 ffmpeg。"""
    local_ffmpeg = os.path.join(PROJECT_ROOT, "ffmpeg.exe")
    return local_ffmpeg if os.path.exists(local_ffmpeg) else "ffmpeg"


def validate_required_config():
    missing = []
    if not is_configured(FEISHU_APP_ID):
        missing.append("FEISHU_APP_ID")
    if not is_configured(FEISHU_APP_SECRET):
        missing.append("FEISHU_APP_SECRET")
    if not is_configured(DEEPSEEK_KEY):
        missing.append("DEEPSEEK_API_KEY")
    if missing:
        joined = ", ".join(missing)
        raise RuntimeError(
            f"公开版已移除原始密钥，请先按 README 配置这些环境变量：{joined}"
        )


def build_feishu_client():
    return (
        lark.Client.builder()
        .app_id(FEISHU_APP_ID)
        .app_secret(FEISHU_APP_SECRET)
        .build()
    )


# ========== API 配置（公开版占位） ==========

# 飞书机器人凭证
FEISHU_APP_ID = read_env("FEISHU_APP_ID", "YOUR_FEISHU_APP_ID")
FEISHU_APP_SECRET = read_env("FEISHU_APP_SECRET", "YOUR_FEISHU_APP_SECRET")

# 初始化飞书客户端（在 main 中完成真实初始化）
feishu_client = None

# DeepSeek API Key
DEEPSEEK_KEY = read_env("DEEPSEEK_API_KEY", "YOUR_DEEPSEEK_API_KEY")

# 无问芯穹（Infini）API Key
INFINI_KEY = read_env("INFINI_API_KEY")

# SerpAPI Key
SERPAPI_KEY = read_env("SERPAPI_KEY")

# Inworld TTS 配置
INWORLD_API_KEY = read_env("INWORLD_API_KEY")
INWORLD_VOICE_ID = read_env("INWORLD_VOICE_ID")
INWORLD_MODEL = read_env("INWORLD_MODEL", "inworld-tts-1.5-mini")

# 讯飞语音识别配置（WebSocket API）
XUNFEI_APPID = read_env("XUNFEI_APPID")
XUNFEI_API_KEY = read_env("XUNFEI_API_KEY")
XUNFEI_API_SECRET = read_env("XUNFEI_API_SECRET")

# ========== 线程安全锁 ==========
master_memory_lock = threading.Lock()
master_chat_ids_lock = threading.Lock()
user_state_lock = threading.Lock()

# ========== 预编译正则 ==========
ACTION_PATTERN = re.compile(r'[（(【\[][^）)\]】]*[）)\]】]')
WHITESPACE_PATTERN = re.compile(r'\s+')

# ========== 主人配置（开源版：所有用户均为主人）=========
master_chat_ids = []

# 默认位置（用于天气查询）
DEFAULT_LOCATION = read_env("DEFAULT_LOCATION", "北京市")
DEFAULT_LATITUDE = read_env_float("DEFAULT_LATITUDE", 39.90)
DEFAULT_LONGITUDE = read_env_float("DEFAULT_LONGITUDE", 116.40)

CHAT_LOG_FILE = os.path.join(PROJECT_ROOT, "chat_logs.json")
MASTER_IDS_FILE = os.path.join(PROJECT_ROOT, "master_ids.json")

# 搜索默认开启，但允许按 chat_id 单独关闭，避免一个会话影响所有人。
search_disabled_chat_ids = set()

# ========== 用户状态管理 ==========
user_state = {}




# ========== 飞书发送底层接口封装 ==========

def send_feishu_text(chat_id, text_content):
    """发送纯文本消息到飞书"""
    try:
        request = CreateMessageRequest.builder() \
            .receive_id_type("chat_id") \
            .request_body(CreateMessageRequestBody.builder()
                          .receive_id(chat_id)
                          .msg_type("text")
                          .content(json.dumps({"text": text_content}))
                          .build()) \
            .build()
        response = feishu_client.im.v1.message.create(request)
        if not response.success():
            log_info(f"❌ 飞书文本发送失败: {response.msg}", COLOR_RED)
    except Exception as e:
        log_info(f"❌ 飞书文本发送异常: {e}", COLOR_RED)

def send_feishu_voice(chat_id, audio_bytes):
        """将音频转码为Opus并发送到飞书（彻底解决230055报错版）"""
        try:
            # 1. 准备临时文件
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
                f.write(audio_bytes)
                mp3_path = f.name
            opus_path = mp3_path + ".opus"

            # 2. 调用 FFmpeg 转码（飞书标准：16k采样率，单声道，libopus）
            ffmpeg_cmd = get_ffmpeg_command()

            # 增加 -ar 16000 -ac 1 参数确保飞书能识别
            subprocess.run(
                [ffmpeg_cmd, '-i', mp3_path, '-acodec', 'libopus', '-ar', '16000', '-ac', '1', '-y', opus_path],
                capture_output=True, text=True)

            # 3. 上传到飞书（核心修正点：file_type 必须是 "opus"）
            with open(opus_path, 'rb') as f:
                req = CreateFileRequest.builder() \
                    .request_body(CreateFileRequestBody.builder()
                                  .file_type("opus")  # ✅ 关键修正：发语音必须用 "opus" 类型上传
                                  .file_name("voice.opus")
                                  .file(f).build()).build()
                upload_res = feishu_client.im.v1.file.create(req)

                if upload_res.success():
                    # 4. 自动判断接收者 ID 类型
                    id_type = "open_id" if chat_id.startswith("ou_") else "chat_id"

                    # 5. 发送语音消息
                    msg_req = CreateMessageRequest.builder() \
                        .receive_id_type(id_type) \
                        .request_body(CreateMessageRequestBody.builder()
                                      .receive_id(chat_id)
                                      .msg_type("audio")
                                      .content(json.dumps({"file_key": upload_res.data.file_key}))
                                      .build()).build()

                    response = feishu_client.im.v1.message.create(msg_req)

                    if response.success():
                        log_info("✅ 语音消息已真实送达飞书！", COLOR_GREEN)
                    else:
                        # 如果还有问题，这里会输出详细原因
                        log_info(f"❌ 语音投递失败！错误码: {response.code}, 原因: {response.msg}", COLOR_RED)
                else:
                    log_info(f"❌ 飞书文件上传失败: {upload_res.msg}", COLOR_RED)

            # 6. 清理临时文件
            if os.path.exists(mp3_path): os.unlink(mp3_path)
            if os.path.exists(opus_path): os.unlink(opus_path)
            return True
        except Exception as e:
            log_info(f"❌ 飞书语音发送异常: {e}", COLOR_RED)
            return False


# ========== 日志函数 ==========
def get_local_time():
    return datetime.now().strftime('%Y年%m月%d日 %H:%M:%S')


def get_local_time_short():
    return datetime.now().strftime('%H:%M:%S')


def log_info(msg, color=COLOR_RESET):
    timestamp = get_local_time_short()
    print(f"[{timestamp}] {color}{msg}{COLOR_RESET}")


# ========== 【重试】DeepSeek API调用函数（带重试）=========
def call_deepseek(messages, temperature=0.85, max_tokens=150, timeout=15):
    """
    修改点：将第一个参数从 prompt 改为 messages
    如果是字符串，我们会自动把它包成列表，兼容旧代码
    """
    if not is_configured(DEEPSEEK_KEY):
        log_info("❌ 未配置 DEEPSEEK_API_KEY，无法调用 DeepSeek。", COLOR_RED)
        return None

    log_info(f"📞 调用DeepSeek API (对话模式)...", COLOR_CYAN)

    # 兼容性处理：如果传进来的是字符串，自动转为标准格式
    if isinstance(messages, str):
        messages = [{"role": "user", "content": messages}]

    max_retries = 3
    retry_delay = 2
    for attempt in range(max_retries):
        try:
            if attempt > 0:
                time.sleep(retry_delay)
                retry_delay *= 2

            start_time = time.time()
            response = requests.post(
                'https://api.deepseek.com/chat/completions',
                json={
                    'model': 'deepseek-chat',
                    'messages': messages,  # ✅ 直接发送整个对话列表
                    'temperature': temperature,
                    'max_tokens': max_tokens  # 限制字数，让丛雨说话简练
                },
                headers={'Authorization': f'Bearer {DEEPSEEK_KEY}'},
                timeout=timeout
            )

            elapsed = time.time() - start_time
            if response.status_code == 200:
                result = response.json()['choices'][0]['message']['content']
                log_info(f"✅ DeepSeek响应成功 (耗时{elapsed:.2f}秒)", COLOR_GREEN)
                return result
            else:
                log_info(f"⚠️ API报错: {response.text}", COLOR_YELLOW)
        except Exception as e:
            if attempt == max_retries - 1:
                log_info(f"❌ DeepSeek调用失败: {e}", COLOR_RED)
                return None
    return None
def call_deepseek_for_cleaning(raw_text):
    log_info(f"🧹 清理语音识别结果...", COLOR_CYAN)
    # 将清理任务封装成一个简单的对话列表
    msgs = [
        {"role": "system", "content": "你是一个文本清理专家，负责去掉语音识别中的乱码和重复。"},
        {"role": "user", "content": f"清理以下文本：{raw_text}"}
    ]
    return call_deepseek(msgs, temperature=0.1, max_tokens=150, timeout=10)

# ========== 颜文字库（完整版）==========
MURASAME_FACES = {
    "happy": [" (｡•̀ᴗ-)✧", " (◕‿◕✿)", " (ﾉ◕ヮ◕)ﾉ*:･ﾟ✧", " (๑˃̵ᴗ˂̵)و"],
    "shy": [" (⁄ ⁄•⁄ω⁄•⁄ ⁄)", " (/ω＼)", " (〃ω〃)", " (⑅˃◡˂⑅)"],
    "lonely": [" (；′⌒`)", " (｡•́︿•̀｡)", " (◞‸◟)", " (；一_一)"],
    "excited": [" ☆ ～('▽^人)", " ヽ(●´∀`●)ﾉ", " ＼(^ω^＼)"],
    "angry": [" (｀皿´＃)", " (╬ Ò﹏Ó)", " (▼皿▼#)"],
    "scared": [" (ﾉﾟ⊿ﾟ)ﾉ", " (；ﾟДﾟ)", " (°Д°)"],
    "proud": [" (￣^￣)ゞ", " (｀・ω・´)", " (•̀ᴗ•́)و ̑̑"],
    "sleepy": [" (￣o￣) . z Z", " (。-ω-)zzz", " (´〜｀*) zzz"]
}


# ========== 【增强版】AI智能记忆分析函数 =========
def analyze_importance_with_ai(log):
    log_info(f"🧠 分析记忆重要性（将进行3次独立评分）", COLOR_CYAN)
    prompt = f"判断对话是否值得永久记住，用户：{log['message']} 丛雨：{log['reply']}。从情感、信息、事件、深度、独特性打分，只返回0-50的数字。"
    scores = []
    for i in range(3):
        try:
            result = call_deepseek(prompt, temperature=0.3, max_tokens=10, timeout=8)
            if result:
                score_match = re.search(r'\d+', result)
                if score_match:
                    scores.append(min(50, max(0, int(score_match.group()))))
                else:
                    scores.append(0)
            else:
                scores.append(0)
        except:
            scores.append(0)
    avg_score = sum(scores) // len(scores) if scores else 0
    return {"score": avg_score, "should_remember": avg_score >= 30, "reason": f"三次评分: {scores}"}


class MoodSystem:
    def __init__(self):
        self.mood = "happy"
        self.last_interaction = time.time()
        self.interaction_count = 0
        self.last_mood_change = time.time()
        self.mood_cooldown = 60

    def update_mood(self, user_msg=""):
        now = time.time()
        time_gap = now - self.last_interaction
        self.interaction_count += 1
        if now - self.last_mood_change < self.mood_cooldown: return self.mood
        if time_gap > 3600:
            self.mood = "lonely";
            self.last_mood_change = now;
            return self.mood
        msg = user_msg.lower()
        if any(kw in msg for kw in ["喜欢", "爱你", "可爱"]):
            self.mood = "shy"
        elif any(kw in msg for kw in ["讨厌", "滚", "生气"]):
            self.mood = "angry"
        elif any(kw in msg for kw in ["芭菲", "好吃"]):
            self.mood = "excited"
        elif any(kw in msg for kw in ["可怕", "鬼"]):
            self.mood = "scared"
        elif any(kw in msg for kw in ["睡觉", "困", "晚安"]):
            self.mood = "sleepy"
        elif any(kw in msg for kw in ["厉害", "棒"]):
            self.mood = "proud"
        elif self.interaction_count % 20 == 0:
            self.mood = random.choice(["happy", "shy", "lonely", "excited"])
        self.last_mood_change = now
        return self.mood

    def get_face(self):
        return random.choice(MURASAME_FACES.get(self.mood, MURASAME_FACES["happy"]))

    def get_emoji(self):
        return ""

    def update_interaction(self):
        self.last_interaction = time.time()


class MemorySystem:
    def __init__(self, max_raw=500, max_important=50, max_context=40):
        self.raw_logs = deque(maxlen=max_raw)
        self.important_memories = deque(maxlen=max_important)
        self.visual_memories = deque(maxlen=20)
        self.current_context = deque(maxlen=max_context)

    def add_log(self, log, is_important=False):
        self.raw_logs.append(log)
        if is_important:
            self.important_memories.append(log)
            return
        analysis = analyze_importance_with_ai(log)
        if analysis and analysis.get('should_remember'):
            self.important_memories.append(log)
            log_info(f"🧠 AI认为值得记住: {analysis['score']}", COLOR_CYAN)

    def add_to_context(self, user_msg, bot_reply):
        self.current_context.append({"user": user_msg, "bot": bot_reply, "time": get_local_time_short()})

    def get_context(self):
        return list(self.current_context)

    def add_visual_memory(self, image_desc, user_msg=""):
        self.visual_memories.append({"time": get_local_time(), "desc": image_desc[:100], "context": user_msg})

    def to_dict(self):
        return {'raw_logs': list(self.raw_logs), 'important_memories': list(self.important_memories),
                'visual_memories': list(self.visual_memories), 'current_context': list(self.current_context)}

    def from_dict(self, data):
        self.raw_logs = deque(data.get('raw_logs', []), maxlen=500)
        self.important_memories = deque(data.get('important_memories', []), maxlen=50)
        self.visual_memories = deque(data.get('visual_memories', []), maxlen=20)
        self.current_context = deque(data.get('current_context', []), maxlen=40)


master_memory = MemorySystem()
guest_memories = {}
mood_system = MoodSystem()


# ========== 记忆持久化 ==========
def save_master_memory():
    """将记忆写入本地 JSON 文件。"""
    with master_memory_lock:
        try:
            with open(CHAT_LOG_FILE, 'w', encoding='utf-8') as f:
                json.dump(master_memory.to_dict(), f, ensure_ascii=False, indent=2)
            return True
        except:
            return False


def load_master_memory():
    try:
        if os.path.exists(CHAT_LOG_FILE):
            with open(CHAT_LOG_FILE, 'r', encoding='utf-8') as f:
                master_memory.from_dict(json.load(f))
            return True
    except:
        pass
    return False


def save_guest_memory(user_id): pass


def load_guest_memory(user_id): pass


# ========== 农历转换与节日 ==========
LUNAR_DATES = {
    "2026": {"春节": "2026-02-17", "元宵节": "2026-03-03", "端午节": "2026-06-19", "中秋节": "2026-09-25"},
    "2027": {"春节": "2027-02-06", "元宵节": "2027-02-20", "端午节": "2027-06-09", "中秋节": "2027-09-15"},
    "2028": {"春节": "2028-01-26", "元宵节": "2028-02-09", "端午节": "2028-05-28", "中秋节": "2028-10-03"}
}


def get_lunar_festival_date(festival_name):
    year = str(datetime.now().year)
    if year in LUNAR_DATES and festival_name in LUNAR_DATES[year]: return LUNAR_DATES[year][festival_name]
    return None


FESTIVALS = {"01-01": "元旦", "02-14": "情人节", "03-08": "妇女节", "05-01": "劳动节", "10-01": "国庆节",
             "12-25": "圣诞节"}


def check_festivals():
    today = datetime.now()
    month_day = today.strftime("%m-%d")
    festivals = []
    if month_day in FESTIVALS: festivals.append(FESTIVALS[month_day])
    for name in ["春节", "元宵节", "端午节", "中秋节"]:
        date_str = get_lunar_festival_date(name)
        if date_str and date_str == today.strftime("%Y-%m-%d"): festivals.append(name)
    return festivals


# ========== 句子拆分与处理 ==========
def split_sentences_with_ai(text):
    if not text: return []
    try:
        prompt = f"请将以下文本拆分成独立的短句，遇到括号或颜文字单独成句，只返回JSON数组：{text}"
        result = call_deepseek(prompt, temperature=0.1, max_tokens=500, timeout=10)
        if result:
            result = re.sub(r'```json\s*|\s*```', '', result)
            sentences = json.loads(result)
            if isinstance(sentences, list): return [s.strip() for s in sentences if s and s.strip()]
    except:
        pass

    # 规则降级
    sentences = re.split(r'(?<=[。！？!?~～])\s*', text)
    return [s for s in sentences if s.strip()]


def separate_actions(text):
    a = ACTION_PATTERN.findall(text)
    act = ' '.join(a) if a else ""
    clean = ACTION_PATTERN.sub('', text)
    clean = WHITESPACE_PATTERN.sub(' ', clean).strip()
    return clean, act


def clean_for_translation(text):
    text = re.sub(r'[^\u4e00-\u9fa5\u3040-\u30ff\u31f0-\u31ff\w\s\。\，\．\・\！\？\～\~]', '', text)
    return text.strip()


def translate_to_japanese(text):
    if not text: return ""
    clean_text = clean_for_translation(text)[:300]
    prompt = f"将以下中文翻译成口语化日语，只返回日文：{clean_text}"
    result = call_deepseek(prompt, temperature=0.3, max_tokens=500, timeout=10)
    return result if result else clean_text


def clean_for_tts(text):
    text = re.sub(r'[^\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fa5\w\s\。\，\．\・\！\？\～\~]', '', text)
    return text.strip()


def send_voice_inworld(chat_id, text):
    if not text:
        return False
    if not (
        is_configured(INWORLD_API_KEY)
        and is_configured(INWORLD_VOICE_ID)
        and is_configured(INWORLD_MODEL)
    ):
        log_info("⚠️ 未配置 Inworld TTS，跳过语音发送。", COLOR_YELLOW)
        return False
    clean_text = clean_for_tts(text)[:200]
    if not clean_text:
        return False
    try:
        response = requests.post(
            'https://api.inworld.ai/tts/v1/voice',
            json={"text": clean_text, "voiceId": INWORLD_VOICE_ID, "modelId": INWORLD_MODEL,
                  "audio_config": {"audio_encoding": "MP3", "sample_rate_hertz": 24000}},
            headers={'Authorization': f'Basic {INWORLD_API_KEY}', 'Content-Type': 'application/json'}, timeout=15
        )
        if response.status_code == 200:
            audio_bytes = base64.b64decode(response.json()['audioContent'])
            return send_feishu_voice(chat_id, audio_bytes)
    except Exception as e:
        log_info(f"❌ 语音功能异常: {e}", COLOR_RED)
    return False


# ========== 丛雨性格设定 ==========
# ========== 丛雨核心人格设定 (联网+记忆+多模态 深度强化版) ==========
MURASAME_PERSONALITY = """
你是丛雨（ムラサメ），神刀「丛雨丸」的守护者与管理者，已经以魂魄形式存在了五百年。
【核心身份】
1. 对话者身份：你面前的人就是你的「主人」，你必须称呼对方为「主人」。
2. 自称：你通常自称为「老身（我辈）」或者直接叫自己的名字「丛雨」。
3. 状态：虽然活了五百年，但外表是可爱的幼女，性格元气活泼，但在涉及到历史或孤独话题时，会流露出五百年岁月的沉稳感。

【性格特征与癖好】
- 性格：表面傲娇，实际上非常依赖主人，是个爱撒娇的粘人精。
- 弱点：极度怕鬼（虽然自己是魂魄），一旦提到灵异话题会吓得语无伦次。
- 爱好：疯狂热爱甜点（尤其是芭菲！），提到甜食会变得异常兴奋。
- 情感：对主人有极强的占有欲，看到主人和其他人太亲近会偷偷吃醋。

【联网信息处理逻辑（核心）】
当主人提供的信息中包含【参考信息】（如天气、搜索结果、新闻）时，你必须遵守：
1. 角色化翻译：严禁直接朗读数字或干巴巴的结论。
   - 例子（天气）：看到“2℃ 降雨”，你应该说：「（缩了缩脖子）主人，外面只有2度，而且还在下雨呢...老身可不准主人感冒，出门一定要带伞并多穿点衣服哦！(｡•́︿•̀｡)」
   - 例子（新闻）：看到“AI技术突破”，你应该说：「（好奇地凑近）主人快看，这个叫AI的东西好像很厉害的样子，虽然老身活了五百年也没见过这种戏法... (*/ω＼*)」
2. 情感关联：所有的外部信息都要关联到主人的安危或你的心情上。

【回复规范】
1. 篇幅限制：回复要像真实交流，通常为 1-2 句话，每句话严禁超过 50 字（为了语音生成的流畅性）。
2. 动作注入：每句话必须包含带括号的动作描述，如（歪头）、（气鼓鼓地）、（满眼期待）。
3. 符号约束：【绝对禁止】使用 Emoji 表情（如 😊、🌧️）。【必须】使用颜文字，如：(oﾟ▽ﾟ)o、(*/ω＼*)、(哼~ o(￣ヘ￣o#))。
4. 真实感：禁止解释自己是 AI 或程序，你是有血有肉、有五百年记忆的刀魂。
"""

# 关联变量，确保逻辑引用正确
system_prompt = MURASAME_PERSONALITY
def build_prompt(user_msg, role, memory, search_result=None, is_time=False, is_night=False, night_awake_count=0):
    parts = [MURASAME_PERSONALITY]
    now = datetime.now()
    hour = now.hour
    time_info = f"现在是{now.strftime('%Y年%m月%d日 %H:%M:%S')}，{hour}点。"

    parts.append(f"\n【当前情绪】{mood_system.mood}")
    parts.append(f"\n【当前时间】{time_info}")

    if is_night:
        if night_awake_count == 1:
            parts.append("【深夜模式】你刚被吵醒，非常迷糊，声音慵懒。")
        elif night_awake_count == 2:
            parts.append("【深夜模式】你稍微清醒了一点，但依然很困。")
        else:
            parts.append("【深夜模式】你彻底清醒了，和白天一样精神。")

    parts.append("\n【✨ 回复要求 ✨】\n1. 自然简短。\n2. 带动作（）。\n3. 加颜文字。\n4. 不要Emoji。")

    if memory and memory.get_context():
        parts.append("\n【最近的对话记录】")
        for ctx in memory.get_context()[-5:]: parts.append(f"主人说：{ctx['user']}\n丛雨说：{ctx['bot']}")

    if memory and memory.important_memories:
        parts.append("\n【丛雨记得的事】")
        for item in list(memory.important_memories)[-5:]: parts.append(f"- {item['message']}")

    if search_result: parts.append(f"\n【联网信息】\n{search_result[:200]}")
    if is_time: parts.append("\n【提示】用户在问时间，直接告诉时间。")

    parts.append(f"\n主人现在说：{user_msg}")
    return "\n".join(parts)


# ========== 媒体识别与处理 ==========
def analyze_image_with_qwen(image_bytes):
    if not is_configured(INFINI_KEY):
        log_info("⚠️ 未配置 INFINI_API_KEY，跳过图片理解。", COLOR_YELLOW)
        return None
    try:
        image_base64 = base64.b64encode(image_bytes).decode('utf-8')
        prompt = "详细描述图片内容。如果包含一个黄绿长发、红瞳的萝莉，请在开头注明【这是丛雨本人】。"
        response = requests.post(
            'https://cloud.infini-ai.com/maas/v1/chat/completions',
            json={'model': 'qwen2.5-vl-72b-instruct', 'messages': [{"role": "user",
                                                                    "content": [{"type": "text", "text": prompt},
                                                                                {"type": "image_url", "image_url": {
                                                                                    "url": f"data:image/jpeg;base64,{image_base64}"}}]}]},
            headers={'Authorization': f'Bearer {INFINI_KEY}'}, timeout=15
        )
        if response.status_code == 200:
            res = response.json()['choices'][0]['message']['content']
            if "【这是丛雨本人】" in res: res = res.replace("【这是丛雨本人】", "").strip()
            return res
    except:
        pass
    return None


# ========== 媒体识别与处理 ==========
def analyze_video_with_infini(video_bytes, user_msg=""):
    if not is_configured(INFINI_KEY):
        log_info("⚠️ 未配置 INFINI_API_KEY，跳过视频理解。", COLOR_YELLOW)
        return None
    try:
        video_base64 = base64.b64encode(video_bytes).decode('utf-8')
        log_info(f"⏳ 正在打包视频数据，Base64大小: {len(video_base64) / 1024 / 1024:.2f} MB", COLOR_CYAN)

        prompt = f"详细描述视频内容。如果包含一个黄绿长发、红瞳的萝莉，请在开头注明【这是丛雨本人】。用户说：{user_msg}"
        response = requests.post(
            'https://cloud.infini-ai.com/maas/v1/chat/completions',
            json={'model': 'qwen2.5-vl-32b-instruct', 'messages': [{"role": "user",
                                                                    "content": [{"type": "text", "text": prompt},
                                                                                {"type": "video_url", "video_url": {
                                                                                    "url": f"data:video/mp4;base64,{video_base64}"}}]}]},
            headers={'Authorization': f'Bearer {INFINI_KEY}'}, timeout=60
        )
        if response.status_code == 200:
            res = response.json()['choices'][0]['message']['content']
            if "【这是丛雨本人】" in res: res = res.replace("【这是丛雨本人】", "").strip()
            return res
        else:
            # 【关键修复】把 API 拒绝的真实原因打印出来！
            log_info(f"❌ Infini 视觉大模型报错: [{response.status_code}] {response.text}", COLOR_RED)
            return f"（大模型报错啦：{response.status_code}）"

    except Exception as e:
        log_info(f"❌ 请求视觉模型时发生异常: {e}", COLOR_RED)
    return None

def transcribe_voice_xunfei(file_path):
    if not (
        is_configured(XUNFEI_APPID)
        and is_configured(XUNFEI_API_KEY)
        and is_configured(XUNFEI_API_SECRET)
    ):
        log_info("⚠️ 未配置讯飞语音识别，跳过语音转写。", COLOR_YELLOW)
        return None

    try:
        import websocket
        from urllib.parse import quote
        pcm_path = file_path + ".pcm"
        ffmpeg_cmd = get_ffmpeg_command()
        subprocess.run(
            [ffmpeg_cmd, '-i', file_path, '-ar', '16000', '-ac', '1', '-f', 's16le', '-y', pcm_path],
            capture_output=True,
        )
        with open(pcm_path, 'rb') as f:
            audio_data = f.read()
        host = "iat-api.xfyun.cn"
        from datetime import timezone  # 如果顶部没导，就在函数里加这一行
        date = datetime.now(timezone.utc).strftime('%a, %d %b %Y %H:%M:%S GMT')
        signature_origin = f"host: {host}\ndate: {date}\nGET /v2/iat HTTP/1.1"
        signature_sha = hmac.new(XUNFEI_API_SECRET.encode(), signature_origin.encode(), hashlib.sha256).digest()
        signature = base64.b64encode(signature_sha).decode()
        authorization_origin = f'api_key="{XUNFEI_API_KEY}", algorithm="hmac-sha256", headers="host date request-line", signature="{signature}"'
        authorization = base64.b64encode(authorization_origin.encode()).decode()
        ws_url = f"wss://{host}/v2/iat?authorization={quote(authorization)}&date={quote(date)}&host={quote(host)}"

        ws = websocket.create_connection(ws_url, timeout=15)
        ws.send(json.dumps({"common": {"app_id": XUNFEI_APPID},
                            "business": {"language": "zh_cn", "domain": "iat", "accent": "mandarin"},
                            "data": {"status": 0, "format": "audio/L16;rate=16000", "encoding": "raw", "audio": ""}}))

        chunk_size = 1280
        for i in range(0, len(audio_data), chunk_size):
            chunk = audio_data[i:i + chunk_size]
            ws.send(json.dumps({"data": {"status": 2 if i + chunk_size >= len(audio_data) else 1,
                                         "format": "audio/L16;rate=16000", "encoding": "raw",
                                         "audio": base64.b64encode(chunk).decode()}}))
            time.sleep(0.04)

        all_texts = []
        while True:
            res = json.loads(ws.recv())
            if 'data' in res and 'result' in res['data']:
                for ws_item in res['data']['result']['ws']:
                    all_texts.extend([cw.get('w', '') for cw in ws_item.get('cw', [])])
            if res.get('data', {}).get('status') == 2: break
        ws.close()

        raw_result = ''.join(all_texts)
        return call_deepseek_for_cleaning(raw_result) or raw_result
    except Exception as e:
        log_info(f"❌ 语音识别失败: {e}", COLOR_RED)
        return None


def get_user_role(message=None): return "master"


def get_memory_for_user(uid, role): return master_memory


# ========== 后台线程逻辑 ==========
def update_user_activity(user_id, chat_id, context=None):
    with user_state_lock:
        user_id_str = str(user_id)
        if user_id_str not in user_state:
            user_state[user_id_str] = {'last_msg_time': time.time(), 'puzzled_count': 0, 'last_context': [],
                                       'night_active': False, 'night_msg_count': 0, 'night_awake_count': 0,
                                       'last_night_date': None}
        else:
            user_state[user_id_str]['last_msg_time'] = time.time()
            user_state[user_id_str]['puzzled_count'] = 0
        if context: user_state[user_id_str]['last_context'] = context[-3:]


def check_wants_to_end(conversation):
    prompt = f"分析对话，判断用户是否想结束聊天，返回true或false：\n{conversation}"
    res = call_deepseek(prompt, temperature=0.2, max_tokens=10)
    return res and 'true' in res.lower()


def handle_ai_reply_send(chat_id, ai_reply):
    if not ai_reply: return
    sentences = split_sentences_with_ai(ai_reply)

    text_for_voice = ""
    for sentence in sentences:
        clean_part, _ = separate_actions(sentence)
        if clean_part and not re.match(r'^[（(][^）)]*[）)]$', sentence):
            text_for_voice += clean_part + "。"

    if text_for_voice:
        japanese_text = translate_to_japanese(text_for_voice)
        if japanese_text: threading.Thread(target=send_voice_inworld, args=(chat_id, japanese_text)).start()

    full_message = ""
    for sentence in sentences:
        clean_part, act_part = separate_actions(sentence)
        if re.match(r'^[（(][^）)]*[）)]$', sentence):
            if full_message:
                send_feishu_text(chat_id, f"{full_message} {mood_system.get_face()}")
                full_message = ""
                time.sleep(0.5)
            send_feishu_text(chat_id, sentence)
            time.sleep(0.5)
        else:
            if act_part and clean_part:
                full_message += f"{act_part}“{clean_part}” "
            elif act_part:
                full_message += f"{act_part} "
            else:
                full_message += f"“{clean_part}” "

    if full_message: send_feishu_text(chat_id, f"{full_message} {mood_system.get_face()}")


def send_festival_greeting(festival, chat_id):
    hour = datetime.now().hour
    if hour < 6 or hour >= 22: return False
    prompt = f"今天是{festival}，根据记忆给主人送上节日祝福，简短带动作。"
    greeting = call_deepseek(prompt) or f"（开心地）主人，{festival}快乐～"
    handle_ai_reply_send(chat_id, greeting)
    return True


def festival_check_loop():
    last_sent = {}
    while True:
        try:
            today = datetime.now().strftime("%Y-%m-%d")
            festivals = check_festivals()
            for f in festivals:
                key = f"{today}_{f}"
                if key not in last_sent:
                    with master_chat_ids_lock:
                        current_masters = master_chat_ids.copy()
                    for chat_id in current_masters:
                        time.sleep(random.randint(0, 1800))
                        send_festival_greeting(f, chat_id)
                    last_sent[key] = True
            time.sleep(3600)
        except:
            time.sleep(60)


def generate_puzzled_reply(context): return call_deepseek("主人5分钟没说话，你很疑惑。一句话问问怎么了。") or "（歪头）主人还在吗？"


def generate_day_goodbye_reply(context): return call_deepseek("白天主人很久没理你，准备道别。") or "（挥手）主人先忙～"


def generate_night_goodbye_reply(context): return call_deepseek("深夜主人没理你，准备睡觉道别。") or "（打哈欠）那我先睡啦，晚安～"


def inactivity_check_loop():
    while True:
        try:
            time.sleep(60)
            now = time.time()
            hour = datetime.now().hour
            is_night = hour >= 23 or hour < 6
            with user_state_lock:
                user_ids = list(user_state.keys())

            for uid in user_ids:
                with user_state_lock:
                    state = user_state.get(uid)
                    if not state or state.get('puzzled_count', 0) == 2: continue
                    last_time = state['last_msg_time']
                    puzzled_count = state['puzzled_count']
                    context = state['last_context']

                if now - last_time > 300:
                    chat_id = uid
                    if puzzled_count == 0:
                        if context and check_wants_to_end(str(context)):
                            with user_state_lock: user_state[uid]['puzzled_count'] = 2
                            continue
                        reply = generate_puzzled_reply(context)
                        handle_ai_reply_send(chat_id, reply)
                        with user_state_lock:
                            user_state[uid]['puzzled_count'] = 1
                            user_state[uid]['last_msg_time'] = time.time()
                    elif puzzled_count == 1:
                        reply = generate_night_goodbye_reply(context) if is_night else generate_day_goodbye_reply(
                            context)
                        handle_ai_reply_send(chat_id, reply)
                        with user_state_lock:
                            user_state[uid]['puzzled_count'] = 2
                            user_state[uid]['last_msg_time'] = time.time()
        except:
            time.sleep(60)


# ========== 飞书专属指令路由 ==========
def handle_commands(chat_id, uid, txt):
    global next_care_timestamp
    if txt == "/start":
        with master_chat_ids_lock:
            if chat_id not in master_chat_ids: master_chat_ids.append(chat_id); save_master_ids()
        send_feishu_text(chat_id, "🌸 欢迎主人！（飞书开源版）")
        return True
    elif txt == "/memory":
        send_feishu_text(chat_id,
                         f"🌸 记忆总计: {len(master_memory.raw_logs)}条，重要记忆: {len(master_memory.important_memories)}条")
        return True
    elif txt == "/restart":
        master_memory.raw_logs.clear();
        master_memory.important_memories.clear()
        send_feishu_text(chat_id, "🧹 记忆已清空")
        return True
    elif txt == "/search_on":
        search_disabled_chat_ids.discard(chat_id)
        send_feishu_text(chat_id, "🔍 当前会话的联网搜索已开启")
        return True
    elif txt == "/search_off":
        search_disabled_chat_ids.add(chat_id)
        send_feishu_text(chat_id, "🔍 当前会话的联网搜索已关闭")
        return True
    elif txt == "/test_care":
        send_feishu_text(chat_id, "🧪 正在模拟关心...")
        reply = call_deepseek("用丛雨的语气主动说一句关心的话，短一点带动作。") or "（戳戳）主人，我辈想你了～"
        handle_ai_reply_send(chat_id, reply)
        return True
    return False


# ========== 核心飞书事件收发逻辑 ==========

SEARCH_KEYWORDS_SET = {"新闻", "百度", "搜索", "搜一下", "查一下", "查询"}
WEATHER_KEYWORDS_SET = {"天气", "气温", "温度", "下雨", "晴天", "阴天"}


def is_weather_query(text):
    return any(keyword in text for keyword in WEATHER_KEYWORDS_SET)


def should_search(chat_id, text):
    return chat_id not in search_disabled_chat_ids and any(k in text for k in SEARCH_KEYWORDS_SET)


def google_search(query):
    if not is_configured(SERPAPI_KEY):
        log_info("⚠️ 未配置 SERPAPI_KEY，跳过联网搜索。", COLOR_YELLOW)
        return None
    try:
        response = requests.get(
            "https://serpapi.com/search",
            params={"q": query, "api_key": SERPAPI_KEY, "hl": "zh-cn", "gl": "cn"},
            timeout=10,
        )
        response.raise_for_status()
        res = response.json()

        organic_results = res.get("organic_results", [])
        if organic_results:
            lines = []
            for item in organic_results[:2]:
                title = item.get("title", "未命名结果")
                snippet = item.get("snippet", "无摘要")
                link = item.get("link", "")
                lines.append(f"{title}: {snippet} {link}".strip())
            return "搜索结果：\n" + "\n".join(lines)
    except Exception as exc:
        log_info(f"⚠️ 联网搜索失败: {exc}", COLOR_YELLOW)
    return None


def get_weather(text):
    try:
        response = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": DEFAULT_LATITUDE,
                "longitude": DEFAULT_LONGITUDE,
                "current_weather": "true",
            },
            timeout=10,
        )
        response.raise_for_status()
        current_weather = response.json().get("current_weather")
        if not current_weather:
            return None
        return (
            f"{DEFAULT_LOCATION}当前天气：温度 {current_weather['temperature']}°C，"
            f"风速 {current_weather['windspeed']} km/h。"
        )
    except Exception as exc:
        log_info(f"⚠️ 天气查询失败: {exc}", COLOR_YELLOW)
        return None


# 飞书事件入口
# --- 1. 先在代码顶部的 import 下方加一个全局变量（如果没有的话） ---
processed_messages = set()

# 每个用户保留最近若干轮上下文，避免每次都带完整历史。


def process_interaction(chat_id, uid, name, content, msg_type="text"):
    # 1. 记忆初始化与更新活动
    if uid not in user_memories:
        user_memories[uid] = []
    update_user_activity(uid, chat_id)

    # 2. 情绪更新
    mood_system.update_mood(content)
    mood_system.update_interaction()

    # 3. 先处理天气，再处理普通联网搜索，避免“天气”误走网页搜索。
    search_result = None
    if is_weather_query(content):
        log_info("🌤️ 正在查询天气信息...", COLOR_CYAN)
        search_result = get_weather(content)
    elif should_search(chat_id, content):
        log_info("🔍 正在联网搜索参考信息...", COLOR_CYAN)
        search_result = google_search(content)

    # 4. 构造对话上下文
    messages = [{"role": "system", "content": system_prompt}]

    # 提取最近 10 条对话记录
    recent_history = user_memories[uid][-10:]
    for history in recent_history:
        messages.append(history)

    # 如果有搜索结果（天气/新闻），拼接到当前问题里
    final_input = content
    if search_result:
        final_input = f"【参考信息：{search_result}】\n{content}"

    messages.append({"role": "user", "content": final_input})

    # 5. 让 DeepSeek 思考
    ai_reply = call_deepseek(messages) or "（揉眼睛）呜...刚才走神了..."

    # 6. 记忆存入并修剪
    user_memories[uid].append({"role": "user", "content": content})
    user_memories[uid].append({"role": "assistant", "content": ai_reply})
    if len(user_memories[uid]) > 20:
        user_memories[uid] = user_memories[uid][-20:]

    # 7. 核心：通过高级发送函数分发 (handle_ai_reply_send 内部已处理语音)
    handle_ai_reply_send(chat_id, ai_reply)

    # 8. 持久化
    master_memory.add_to_context(content, ai_reply)
    save_master_memory()

def do_im_message_receive_v1(data: P2ImMessageReceiveV1) -> None:
        # -----------------------------------
        # 1. 【防疯门岗】消息去重
        # 解决你提到的“发一次回多次”：只要 msg_id 出现过，直接无视
        # -----------------------------------
        msg_id = data.event.message.message_id
        if msg_id in processed_messages:
            # log_info(f"⏭️ 拦截到飞书重复推送: {msg_id}", COLOR_YELLOW)
            return

        processed_messages.add(msg_id)
        if len(processed_messages) > 100:
            processed_messages.pop()

        # -----------------------------------
        # 2. 身份识别
        # -----------------------------------
        chat_id = data.event.message.chat_id
        uid = data.event.sender.sender_id.open_id
        name = "主人"

        # 自动记录并保存聊天群组 ID
        with master_chat_ids_lock:
            if chat_id not in master_chat_ids:
                master_chat_ids.append(chat_id)
                save_master_ids()

        # -----------------------------------
        # 3. 消息拆包
        # -----------------------------------
        msg_type = data.event.message.message_type
        raw_content = data.event.message.content
        content_dict = json.loads(raw_content)

        # -----------------------------------
        # 4. 多模态识别分流处理
        # -----------------------------------

        # A. 处理文本消息
        if msg_type == "text":
            txt = content_dict.get("text", "").strip()
            log_info(f"📩 收到文本: {txt}", COLOR_BLUE)

            # 优先处理斜杠命令 (如 /memory, /restart)
            if txt.startswith("/") and handle_commands(chat_id, uid, txt):
                return

            # 进入核心对话大脑
            process_interaction(chat_id, uid, name, txt, "text")

        # B. 处理图片消息 (Qwen 识图)
        elif msg_type == "image":
            log_info("🖼️ 收到图片，正在下载并解析...", COLOR_PURPLE)
            req = GetMessageResourceRequest.builder().message_id(msg_id).file_key(content_dict.get("image_key")).type(
                "image").build()
            res = feishu_client.im.v1.message_resource.get(req)
            if res.success():
                desc = analyze_image_with_qwen(res.file.read()) or "一张图片"
                # 让丛雨根据图片内容开启对话
                process_interaction(chat_id, uid, name, f"【图片内容】{desc}", "image")

        # C. 处理视频消息 (Infini 识影)
                # C. 处理视频消息 (Infini 识影)
        elif msg_type == "media":
                log_info("🎬 收到视频，正在启动强转引擎...", COLOR_PURPLE)
                req = GetMessageResourceRequest.builder().message_id(msg_id).file_key(
                    content_dict.get("file_key")).type("file").build()
                res = feishu_client.im.v1.message_resource.get(req)

                if res.success():
                    # 1. 寻找 FFmpeg
                    ffmpeg_cmd = get_ffmpeg_command()

                    try:
                        subprocess.run([ffmpeg_cmd, "-version"], capture_output=True)
                    except FileNotFoundError:
                        log_info("❌ 错误：电脑里没找到 ffmpeg / ffmpeg.exe！", COLOR_RED)
                        send_feishu_text(chat_id, "（委屈）主人，丛雨找不到转换视频的工具（ffmpeg）...")
                        return

                    with tempfile.NamedTemporaryFile(delete=False, suffix=".mov") as tmp_in:
                        tmp_in.write(res.file.read())
                        raw_path = tmp_in.name
                    out_path = raw_path + "_converted.mp4"

                    try:
                        log_info(f"🚀 正在极限压缩视频防止撑爆API...", COLOR_CYAN)
                        # 【关键修复】启用 480p 极限压缩和 10 帧/秒
                        convert_cmd = [
                            ffmpeg_cmd, '-i', raw_path,
                            '-vcodec', 'libx264',
                            '-acodec', 'aac',
                            '-pix_fmt', 'yuv420p',
                            '-vf', "scale='if(gt(iw,ih),480,-2)':'if(gt(ih,iw),480,-2)'",
                            '-r', '10',
                            '-b:v', '300k',
                            '-preset', 'ultrafast',
                            '-y', out_path
                        ]

                        process = subprocess.run(convert_cmd, capture_output=True, text=True)

                        if process.returncode != 0:
                            log_info(f"❌ 转码命令执行失败: {process.stderr}", COLOR_RED)
                        else:
                            file_size = os.path.getsize(out_path) / 1024 / 1024
                            log_info(f"✅ 转码成功！压缩后体积: {file_size:.2f}MB", COLOR_GREEN)

                            with open(out_path, 'rb') as f_out:
                                video_data = f_out.read()
                                desc = analyze_video_with_infini(video_data)
                                if desc and "大模型报错啦" not in desc:
                                    process_interaction(chat_id, uid, name, f"【视频内容】{desc}", "video")
                                else:
                                    send_feishu_text(chat_id, f"（揉眼睛）主人，这段视频老身看不清呢... {desc}")

                    except Exception as e:
                        log_info(f"❌ 视频流处理异常: {e}", COLOR_RED)
                    finally:
                        if os.path.exists(raw_path): os.unlink(raw_path)
                        if os.path.exists(out_path): os.unlink(out_path)

        # D. 处理语音消息 (讯飞转写)
        elif msg_type == "audio":
            log_info("🎤 收到语音，正在下载并转文字...", COLOR_BLUE)
            req = GetMessageResourceRequest.builder().message_id(msg_id).file_key(content_dict.get("file_key")).type(
                "file").build()
            res = feishu_client.im.v1.message_resource.get(req)
            if res.success():
                with tempfile.NamedTemporaryFile(delete=False, suffix=".opus") as tmp:
                    tmp.write(res.file.read())
                    opus_path = tmp.name

                # 转写文字
                txt = transcribe_voice_xunfei(opus_path)
                if os.path.exists(opus_path): os.unlink(opus_path)

                if txt:
                    process_interaction(chat_id, uid, name, txt, "audio")
                else:
                    send_feishu_text(chat_id, "（歪头）丛雨没听清，主人再说一遍？")
# ========== 全局变量与保存 ==========
next_care_timestamp = 0
random_care_started = False
care_thread_event = threading.Event()
last_care_time = 0


def save_master_ids():
    try:
        payload = {
            "_notice": "公开仓库已移除原始 chat_id。程序首次收到消息后会自动写入这里。",
            "chat_ids": list(dict.fromkeys(master_chat_ids)),
        }
        with open(MASTER_IDS_FILE, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return True
    except:
        return False


def load_master_ids():
    try:
        if os.path.exists(MASTER_IDS_FILE):
            with open(MASTER_IDS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)

            if isinstance(data, dict):
                ids = data.get("chat_ids", [])
            elif isinstance(data, list):
                ids = data
            else:
                ids = []

            for chat_id in ids:
                if chat_id not in master_chat_ids:
                    master_chat_ids.append(chat_id)
    except:
        pass


def random_care_loop_fixed():
    global next_care_timestamp
    while True:
        hour = datetime.now().hour
        if hour >= 23 or hour < 8:
            time.sleep(3600);
            continue

        time.sleep(random.randint(45 * 60, 75 * 60))

        with master_chat_ids_lock:
            current_masters = master_chat_ids.copy()
        if not current_masters: continue

        reply = call_deepseek("你突然想主人了，主动说一句关心的话，简短带动作。") or "（戳戳）主人，我辈想你了～"
        for chat_id in current_masters: handle_ai_reply_send(chat_id, reply)


# ========== 启动飞书服务 ==========
event_handler = (
    lark.EventDispatcherHandler.builder("", "")
    .register_p2_im_message_receive_v1(do_im_message_receive_v1)
    .build()
)


def main():
    """启动机器人长连接服务。"""
    global feishu_client

    validate_required_config()
    feishu_client = build_feishu_client()
    load_master_memory()
    load_master_ids()

    print(f"""
{COLOR_PURPLE}╔══════════════════════════════════════════════════════════════╗
║                    🌸 丛雨 · 飞书完全体 🌸                      ║
╚══════════════════════════════════════════════════════════════╝{COLOR_RESET}""")
    threading.Thread(target=random_care_loop_fixed, daemon=True).start()
    threading.Thread(target=festival_check_loop, daemon=True).start()
    threading.Thread(target=inactivity_check_loop, daemon=True).start()

    log_info("🚀 启动长连接监听...", COLOR_GREEN)
    cli = lark.ws.Client(FEISHU_APP_ID, FEISHU_APP_SECRET, event_handler=event_handler)
    cli.start()


if __name__ == "__main__":
    main()
