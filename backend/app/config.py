from pathlib import Path

from dotenv import load_dotenv
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# .env lives at the repo root (one .env for docker compose and the backend
# alike), not in backend/ - resolve it relative to this file, not cwd, so it
# is found the same way whether run from repo root, backend/, or alembic.
_REPO_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"

# pydantic-settings' env_file loads values into the Settings object only -
# it does not export them to os.environ. A few things (LangGraph's
# LANGGRAPH_STRICT_MSGPACK, read via os.getenv at import time) need a real
# process env var, so load .env into the process too. Safe to call more than
# once; load_dotenv never overrides a variable the shell already set.
load_dotenv(_REPO_ROOT_ENV)

DEFAULT_SECRET_KEY = "change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_REPO_ROOT_ENV, extra="ignore")

    env: str = "dev"
    log_level: str = "INFO"
    secret_key: str = DEFAULT_SECRET_KEY
    public_base_url: str = "http://localhost:8000"

    # database
    database_url: str = "postgresql+asyncpg://support:support@localhost:5432/support"
    checkpoint_database_url: str = "postgresql://support:support@localhost:5432/support"
    langgraph_strict_msgpack: bool = True
    db_pool_size: int = 5
    checkpoint_pool_size: int = 5

    # redis
    redis_url: str = "redis://localhost:6379/0"

    # llm
    llm_provider: str = "stub"  # tokenrouter | gemini | groq | stub
    llm_fallback_provider: str = "groq"
    judge_provider: str = "groq"  # provider for the eval judge only
    gemini_api_key: str = ""
    groq_api_key: str = ""
    tokenrouter_api_key: str = ""
    tokenrouter_base_url: str = "https://api.tokenrouter.com/v1"

    model_classify: str = "gemini-3.5-flash-lite"
    model_reason: str = "gemini-3.5-flash-lite"
    model_verify: str = "gemini-3.5-flash-lite"
    model_summarize: str = "gemini-3.5-flash-lite"
    fallback_model_classify: str = "openai/gpt-oss-20b"
    fallback_model_reason: str = "openai/gpt-oss-120b"
    judge_model: str = "openai/gpt-oss-120b"
    # Optional per-role routes: an ordered, comma-separated list of
    # provider:model tried in turn, e.g. "gemini:gemini-3.5-flash-lite,
    # tokenrouter:deepseek/...". Empty = the llm_provider/llm_fallback_provider
    # pair with the model_* / fallback_model_* ids above. Lets a slow model
    # serve only the roles where its quality matters.
    route_classify: str = ""
    route_reason: str = ""
    route_specialist: str = ""
    route_verify: str = ""
    route_summarize: str = ""
    route_judge: str = ""  # eval judge; empty = judge_provider:judge_model
    # Intent classification engine: "llm" (classify prompt) or "decision"
    # (Gemini Decisions API - calibrated probabilities, no generated text;
    # falls back to the llm path on any error).
    classify_engine: str = "llm"
    decision_model: str = "gemini-decision-1"
    decision_base_url: str = "https://generativelanguage.googleapis.com/v1beta"

    llm_timeout_seconds: int = 30
    llm_max_retries: int = 3
    # Redis cache of LLM responses keyed on (provider, model, prompt, tools,
    # schema). Off in production - meant for eval reruns and demos, where
    # the same prompt repeats and free-tier quota is the bottleneck.
    llm_cache_enabled: bool = False
    llm_cache_ttl_seconds: int = 7 * 24 * 3600

    # tracing (Langfuse, self-hosted or cloud) - off unless both keys are set
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "http://localhost:3001"

    # PII redaction: "presidio" (spaCy NER + pattern recognizers) or "regex"
    # (the original card/OTP rules only, no model load)
    pii_engine: str = "presidio"
    pii_spacy_model: str = "en_core_web_sm"

    # embeddings
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384

    # retrieval
    retrieval_top_k_dense: int = 20
    retrieval_top_k_sparse: int = 20
    retrieval_final_k: int = 5
    retrieval_score_min: float = 0.55
    # flashrank cross-encoder over the fused candidates (app/rag/rerank.py).
    # Falls back to plain RRF order if the model can't load.
    reranker_enabled: bool = True
    reranker_model: str = "ms-marco-TinyBERT-L-2-v2"
    reranker_candidates: int = 20  # fused hits passed to the reranker

    # agent policy
    intent_confidence_min: float = 0.60
    max_ai_turns: int = 4
    max_tool_calls: int = 5
    auto_refund_ceiling: float = 1000.00
    investigation_wait_hours: int = 24  # after a "delivered" scan
    investigation_stuck_days: int = 3  # past the promised date, still not delivered
    max_clarifications: int = 2  # clarifying questions in a row before a handoff
    max_verify_repairs: int = 2
    conversation_idle_hours: int = 24
    # Given to customers when a product hurt someone or they may harm
    # themselves. India by default - change both for another country.
    emergency_number: str = "112"
    crisis_line: str = "Tele-MANAS on 14416 (free, 24 hours a day)"

    # whatsapp
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_from: str = "whatsapp:+14155238886"
    twilio_validate_signature: bool = True

    # email
    email_enabled: bool = False
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    support_email: str = ""
    support_email_app_password: str = ""

    # voice
    voice_enabled: bool = False
    stt_api_fallback: str = "whisper-large-v3"

    # eval ablations (Stage 11) - None in production; the eval harness sets
    # this per run to knock out one piece of the pipeline at a time.
    # no_rag | no_verify | dense_only | all_tools | single_agent | no_rerank
    eval_ablation: str | None = None

    @property
    def is_dev(self) -> bool:
        return self.env == "dev"

    @model_validator(mode="after")
    def _require_a_real_secret(self) -> "Settings":
        # Anyone can read the default in this repo and sign their own tokens
        if not self.is_dev and self.secret_key in ("", DEFAULT_SECRET_KEY):
            raise ValueError("SECRET_KEY must be set to a private value when ENV is not dev")
        return self


settings = Settings()
