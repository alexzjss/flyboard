import json

import torch

from datagen.reward import binary_reward
from train.common import (args_for, completion_log_probs, encode, observation_mode, optimizer_for,
                          read_rows, response_budget, rollout, samples, save, set_training, setup)


def advantages(rewards):
    return (rewards - rewards.mean()) / rewards.std(unbiased=False).clamp_min(1e-6)


def grpo_loss(current, old, reference, advantage, beta, epsilon=0.2):
    ratio = (current - old).exp()
    surrogate = torch.minimum(ratio * advantage, ratio.clamp(1 - epsilon, 1 + epsilon) * advantage)
    difference = reference - current
    kl = difference.exp() - difference - 1
    return (-surrogate + beta * kl).mean()


def main():
    args, cfg = args_for("Group relative policy optimization with DOM rewards", training=True)
    if cfg["group_size"] < 2 or cfg["temperature"] <= 0:
        raise SystemExit("GRPO requires group_size >= 2 and positive temperature")
    rows = read_rows(args.data, args.limit)
    model, processor = setup(cfg, args.adapter, training=True)
    optimizer = optimizer_for(model, cfg["lr"])
    stream = samples(rows, cfg)
    temperature = cfg["temperature"]
    for step in range(cfg["steps"]):
        row = next(stream)
        mode = observation_mode(cfg, step)
        prompt = encode(processor, row, args.data.parent, mode, cfg["max_image_edge"], model.device)
        model.gradient_checkpointing_disable()
        model.eval()
        budget = response_budget(row, cfg["max_new_tokens"])
        completions = [rollout(model, processor, prompt, budget, temperature)
                       for _ in range(cfg["group_size"])]
        tokens = [ids for ids, _ in completions]
        rewards = [binary_reward(decoded, row["verifier"]) for _, decoded in completions]
        advantage = advantages(torch.tensor(rewards, device=model.device, dtype=torch.float32))
        with torch.no_grad():
            if cfg["beta"]:
                with model.disable_adapter():
                    reference = [completion_log_probs(model, prompt, ids, temperature) for ids in tokens]
            else:
                reference = [None] * len(tokens)
        set_training(model, cfg["checkpointing"])
        old = []
        for update in range(cfg["policy_updates"]):
            optimizer.zero_grad(set_to_none=True)
            mean_loss = 0.0
            for index, (ids, ref, score) in enumerate(zip(tokens, reference, advantage)):
                current = completion_log_probs(model, prompt, ids, temperature)
                if update == 0:
                    old.append(current.detach())
                loss = grpo_loss(current, old[index], ref if ref is not None else old[index],
                                 score, cfg["beta"]) / len(tokens)
                loss.backward()
                mean_loss += loss.item()
            grad = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
            optimizer.step()
        print(json.dumps({"step": step + 1, "mode": mode, "task": row["kind"], "rewards": rewards,
                          "lengths": [ids.shape[1] for ids in tokens],
                          "loss": round(mean_loss, 6), "grad_norm": round(grad.item(), 6)}), flush=True)
    save(model, processor, args.output, cfg)


if __name__ == "__main__":
    main()
