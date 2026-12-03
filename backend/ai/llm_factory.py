"""
LLM provider factory.

Returns the appropriate LLM instance based on configuration.
Default is Google Gemini for local development.

Set LLM_PROVIDER env var to switch:
    - "gemini"   → Google Gemini (default, requires GOOGLE_API_KEY)
    - "bedrock"  → Amazon Bedrock (requires AWS credentials)
    - "nvidia"   → NVIDIA NIM hosted API, OpenAI-compatible (requires NVIDIA_API_KEY;
                   optional NVIDIA_MODEL, default poolside/laguna-xs-2.1)

Bedrock config env vars:
    AWS_REGION             (default: us-east-1)
    BEDROCK_MODEL_ID       (default: anthropic.claude-3-5-sonnet-20241022-v2:0)
"""

import os
import dotenv
from typing import Optional

dotenv.load_dotenv()


def create_llm(temperature: float = 0.2, provider: Optional[str] = None):
    """
    Create and return an LLM instance via LangChain.
    
    Args:
        temperature: Sampling temperature (0.0 = deterministic, 1.0 = creative)
        provider: "gemini" or "bedrock". If None, reads LLM_PROVIDER env var.
        
    Returns:
        A LangChain BaseChatModel, or None if credentials are missing.
    """
    provider = provider or os.getenv("LLM_PROVIDER", "gemini").lower()

    if provider == "nvidia":
        return _create_nvidia(temperature)
    if provider == "bedrock":
        return _create_bedrock(temperature)
    elif provider == "gemini":
        return _create_gemini(temperature)
    else:
        raise ValueError(
            f"Unknown LLM provider: '{provider}'. "
            f"Supported: 'gemini', 'bedrock', 'nvidia'"
        )


def _create_gemini(temperature: float):
    """Create Google Gemini LLM via LangChain."""
    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        print("[LLM] Warning: GOOGLE_API_KEY not found. AI features disabled.")
        return None

    try:
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(
            model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            google_api_key=api_key,
            temperature=temperature,
            convert_system_message_to_human=True,
        )
        print(f"[LLM] Using Google Gemini ({llm.model})")
        return llm
    except ImportError:
        print("[LLM] Error: langchain-google-genai not installed.")
        return None


def _create_bedrock(temperature: float):
    """Create Amazon Bedrock LLM via LangChain."""
    region = os.getenv("AWS_REGION", "us-east-1")
    model_id = os.getenv(
        "BEDROCK_MODEL_ID",
        "anthropic.claude-3-5-sonnet-20241022-v2:0"
    )

    try:
        from langchain_aws import ChatBedrock

        llm = ChatBedrock(
            model_id=model_id,
            region_name=region,
            model_kwargs={
                "temperature": temperature,
                "max_tokens": 4096,
            },
        )
        print(f"[LLM] Using Amazon Bedrock ({model_id}) in {region}")
        return llm
    except ImportError:
        print(
            "[LLM] Error: langchain-aws not installed. "
            "Install with: pip install langchain-aws"
        )
        return None
    except Exception as e:
        print(f"[LLM] Error initializing Bedrock: {e}")
        return None


def _create_nvidia(temperature: float):
    """NVIDIA NIM (build.nvidia.com) via its OpenAI-compatible endpoint."""
    api_key = os.getenv("NVIDIA_API_KEY")
    if not api_key:
        print("[LLM] Warning: NVIDIA_API_KEY not found. AI features disabled.")
        return None
    try:
        from langchain_openai import ChatOpenAI

        model = os.getenv("NVIDIA_MODEL", "poolside/laguna-xs-2.1")
        llm = ChatOpenAI(
            model=model,
            api_key=api_key,
            base_url=os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"),
            temperature=temperature,
            max_tokens=int(os.getenv("NVIDIA_MAX_TOKENS", "1024")),
            timeout=60,
            max_retries=3,
        )
        print(f"[LLM] Using NVIDIA NIM ({model})")
        return llm
    except ImportError:
        print("[LLM] Error: langchain-openai not installed. Install with: pip install langchain-openai")
        return None
