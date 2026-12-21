import argparse
import json
import random
from pathlib import Path

import torch
from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
from PIL import Image
from transformers import AutoModelForImageTextToText, AutoProcessor, BitsAndBytesConfig

from datagen.actions import native, tool_schema

GROUNDING = {"direct", "functional", "absent"}
TYPING = {"literal", "compose"}
# Holo 3.1 native calls, including the end token: click <= 42, drag <= 72.
CLICK_BUDGET = 44
TRAJECTORY_BUDGET = 76
DEFAULTS = {
    "model": "Hcompany/Holo-3.1-0.8B", "device": "auto", "precision": "auto",
    "quantized": False, "mode": "mixed", "steps": 100, "lr": 0.0001, "rank": 8,
    "seed": 42, "max_image_edge": 640, "max_new_tokens": 96, "threads": 4,
    "group_size": 4, "temperature": 0.8, "beta": 0.02, "policy_updates": 2,
    "checkpointing": True, "grad_accumulation": 1,
}


def args_for(description, training=False, benchmark=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--adapter")
    parser.add_argument("--mode", choices=["tree", "delta", "image", "mixed"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-new-tokens", type=int)
    if training:
        parser.add_argument("--output", type=Path, required=True)
        parser.add_argument("--steps", type=int)
    if benchmark:
        parser.add_argument("--smoke", action="store_true", help="Score one click, absence, dictation and composition")
    args = parser.parse_args()
    if benchmark and args.smoke and args.limit is not None:
        parser.error("--smoke and --limit are mutually exclusive")
    cfg = DEFAULTS.copy()
    if args.config:
        overrides = json.loads(args.config.read_text())
        if overrides.keys() - DEFAULTS.keys():
            parser.error(f"Unknown config keys: {sorted(overrides.keys() - DEFAULTS.keys())}")
        cfg.update(overrides)
    for name in ("mode", "steps", "max_new_tokens"):
        if getattr(args, name, None) is not None:
            cfg[name] = getattr(args, name)
    if min(cfg[k] for k in ("steps", "max_image_edge", "max_new_tokens", "policy_updates",
                            "grad_accumulation")) < 1 or args.limit is not None and args.limit < 1:
        parser.error("Step counts, image size, token budget and limit must be positive")
    return args, cfg


def read_rows(path, limit=None):
    with path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for i, line in enumerate(stream) if limit is None or i < limit]
    if not rows:
        raise ValueError(f"No samples in {path}")
    return rows


def setup(cfg, adapter=None, training=False):
    random.seed(cfg["seed"])
    torch.manual_seed(cfg["seed"])
    torch.set_num_threads(cfg["threads"])
    device = cfg["device"]
    if device == "auto":
        device = "cuda:0" if torch.cuda.is_available() else "cpu"
    if cfg["quantized"] and not device.startswith("cuda"):
        raise ValueError("This QLoRA configuration requires CUDA")
    precision = cfg["precision"]
    if precision == "auto":
        precision = "float32" if not device.startswith("cuda") else (
            "bfloat16" if torch.cuda.is_bf16_supported(including_emulation=False) else "float16")
    dtype = getattr(torch, precision)
    opts = {"dtype": dtype, "device_map": {"": device}, "attn_implementation": "sdpa"}
    if cfg["quantized"]:
        opts["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=dtype,
        )
    processor = AutoProcessor.from_pretrained(cfg["model"])
    model = AutoModelForImageTextToText.from_pretrained(cfg["model"], **opts)
    if training and cfg["quantized"]:
        model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=False)
    if adapter:
        model = PeftModel.from_pretrained(model, adapter, is_trainable=training)
    elif training:
        model = get_peft_model(model, LoraConfig(
            r=cfg["rank"], lora_alpha=2 * cfg["rank"],
            target_modules=r"model\.language_model\.layers\.\d+\..*\.(q_proj|k_proj|v_proj|o_proj|gate_proj|up_proj|down_proj)",
            task_type="CAUSAL_LM",
        ))
    return model, processor


def observation_mode(cfg, index):
    return ("image", "delta", "tree")[index % 3] if cfg["mode"] == "mixed" else cfg["mode"]


def response_budget(row, cap):
    if row["kind"] in GROUNDING:
        return CLICK_BUDGET
    if row["kind"] in TYPING:
        just_focused = row["history"] and row["history"][-1]["action"] == "click"
        if just_focused:
            budget = 80 if row["kind"] == "compose" else 64
            return max(CLICK_BUDGET, min(budget, cap))
        return CLICK_BUDGET
    return TRAJECTORY_BUDGET


def encode(processor, row, root, mode, max_edge, device):
    text = row["instruction"]
    if row["history"]:
        text += "\nPrevious actions: " + json.dumps(row["history"], ensure_ascii=False, separators=(",", ":"))
    content = []
    image = None
    if mode == "image":
        with Image.open(root / row["image"]) as source:
            image = source.convert("RGB")
            image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        content.append({"type": "image"})
    elif mode == "tree":
        text += "\nUI tree (bounds normalized to 0–1000):\n" + row["tree"]
    elif mode == "delta":
        if row["previous_tree"]:
            text += "\nPrevious UI tree:\n" + row["previous_tree"]
        text += "\nUI changes (+ add, ~ replace, - remove; bounds 0–1000):\n" + row["delta"]
    else:
        raise ValueError(f"Unknown observation mode: {mode}")
    content.append({"type": "text", "text": text})
    tools = tool_schema()
    if row["kind"] in GROUNDING:
        names = {"click", "not_found"}
        tools = [tool for tool in tools if tool["function"]["name"] in names]
    elif row["kind"] in TYPING:
        names = {"click", "type", "hotkey", "done", "not_found", "ask_user"}
        tools = [tool for tool in tools if tool["function"]["name"] in names]
    messages = [
        {"role": "system", "content": "Return exactly one GUI tool call, with no explanation. Coordinate origin is top left."},
        {"role": "user", "content": content},
    ]
    prompt = processor.apply_chat_template(messages, tools=tools, tokenize=False,
                                           add_generation_prompt=True, enable_thinking=False)
    return processor(text=[prompt], images=[image] if image else None,
                     return_tensors="pt", add_special_tokens=False).to(device)


def target_tokens(processor, row, device):
    return processor.tokenizer(native(row["action"]) + "<|im_end|>",
                               add_special_tokens=False, return_tensors="pt").input_ids.to(device)


def completion_log_probs(model, prompt, completion, temperature=1.0):
    length = prompt["input_ids"].shape[1]
    tail = completion.shape[1]
    payload = dict(prompt)
    payload["input_ids"] = torch.cat([payload["input_ids"], completion], dim=1)
    payload["attention_mask"] = torch.cat([payload["attention_mask"], torch.ones_like(completion)], dim=1)
    if "mm_token_type_ids" in payload:
        payload["mm_token_type_ids"] = torch.cat([payload["mm_token_type_ids"],
                                                  torch.zeros_like(completion)], dim=1)
    positions = torch.arange(length - 1, length + tail - 1, device=completion.device)
    logits = model(**payload, use_cache=False, logits_to_keep=positions).logits.float()
    return (logits / temperature).log_softmax(-1).gather(-1, completion.unsqueeze(-1)).squeeze(-1)


@torch.no_grad()
def rollout(model, processor, prompt, max_tokens, temperature=0):
    opts = {"do_sample": temperature > 0}
    if temperature > 0:
        opts.update(temperature=temperature, top_p=1.0, top_k=0)
    end_id = processor.tokenizer.convert_tokens_to_ids("<|im_end|>")
    generated = model.generate(**prompt, max_new_tokens=max_tokens, use_cache=True,
                               eos_token_id=end_id, pad_token_id=end_id, **opts)
    completion = generated[:, prompt["input_ids"].shape[1]:]
    return completion, processor.tokenizer.decode(completion[0], skip_special_tokens=True)


def set_training(model, checkpointing):
    model.train()
    if checkpointing:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.enable_input_require_grads()


def optimizer_for(model, lr):
    return torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=lr)


def save(model, processor, output, cfg):
    model.save_pretrained(output)
    processor.save_pretrained(output)
    (output / "flyboard_config.json").write_text(json.dumps(cfg, indent=2) + "\n")


def samples(rows, cfg):
    order = random.Random(cfg["seed"])
    while True:
        order.shuffle(rows)
        yield from rows
