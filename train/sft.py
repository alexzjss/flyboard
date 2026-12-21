import json

import torch

from train.common import (args_for, completion_log_probs, encode, observation_mode,
                          optimizer_for, read_rows, samples, save, set_training, setup, target_tokens)


def main():
    args, cfg = args_for("Supervised LoRA fine-tuning", training=True)
    rows = read_rows(args.data, args.limit)
    model, processor = setup(cfg, args.adapter, training=True)
    set_training(model, cfg["checkpointing"])
    model.print_trainable_parameters()
    optimizer = optimizer_for(model, cfg["lr"])
    stream = samples(rows, cfg)
    accumulation = cfg["grad_accumulation"]
    for step in range(cfg["steps"]):
        optimizer.zero_grad(set_to_none=True)
        mean_loss = 0.0
        for batch in range(accumulation):
            row = next(stream)
            mode = observation_mode(cfg, step * accumulation + batch)
            prompt = encode(processor, row, args.data.parent, mode, cfg["max_image_edge"], model.device)
            target = target_tokens(processor, row, model.device)
            loss = -completion_log_probs(model, prompt, target).mean()
            (loss / accumulation).backward()
            mean_loss += loss.item() / accumulation
        grad = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
        optimizer.step()
        print(json.dumps({"step": step + 1, "mode": mode, "task": row["kind"], "action": row["action"]["action"],
                          "loss": round(mean_loss, 5),
                          "grad_norm": round(grad.item(), 5)}), flush=True)
    save(model, processor, args.output, cfg)


if __name__ == "__main__":
    main()
