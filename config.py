import os

MODE = os.getenv("LLM_MODE", "local")

_ENDPOINTS = {
    "cloud": {
        "base_url": "https://api.deepseek.com",
        "api_key": os.getenv("DEEPSEEK_API_KEY", ""),
        "model": "deepseek-flash",
    },
    "local": {
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "ollama",
        "model": "minicpm5:latest",
        "extra": {"think": False},
        "max_tokens": 2048,
    },
}

CFG = _ENDPOINTS[MODE]
CLOUD = _ENDPOINTS["cloud"]
LOCAL = _ENDPOINTS["local"]