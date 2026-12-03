"""Fine-tune the Qwen LoRA directly on the two reviewed-hint decisions."""

import argparse
import json
from pathlib import Path

from desktopcat.child_hints import LOCAL_CHOICES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('data', type=Path)
    parser.add_argument('adapter', type=Path)
    parser.add_argument('--steps', type=int, default=160)
    args = parser.parse_args()

    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim
    import numpy as np
    from mlx_lm import load
    from mlx_lm.tuner import TrainingArgs, linear_to_lora_layers, train
    from mlx_lm.tuner.datasets import CacheDataset, ChatDataset

    model, tokenizer = load(str(args.base))
    ids = tuple(map(int, LOCAL_CHOICES['logit_bias']))
    if tuple(tuple(tokenizer.encode(label, add_special_tokens=False)) for label in 'AB') != tuple((i,) for i in ids):
        raise ValueError('本机模型词表不匹配，预期使用已固定版本的 Qwen2.5 tokenizer')

    def dataset(split):
        records = [json.loads(line) for line in (args.data / f'{split}.jsonl').read_text(encoding='utf-8').splitlines()]
        return CacheDataset(ChatDataset(records, tokenizer, mask_prompt=True))

    def decision_loss(model, batch, lengths):
        # The first assistant token is the only product decision. Ignore EOS and prompt tokens.
        rows, position = mx.arange(batch.shape[0]), lengths[:, 0]
        logits = model(batch[:, :-1])[rows, position - 1, :].astype(mx.float32)
        labels = (batch[rows, position] == ids[1]).astype(mx.int32)
        decisions = logits[:, mx.array(ids)]
        return nn.losses.cross_entropy(decisions, labels, reduction='mean'), mx.array(batch.shape[0])

    mx.random.seed(42)
    np.random.seed(42)
    model.freeze()
    parameters = {'rank': 8, 'dropout': 0.0, 'scale': 8.0}
    linear_to_lora_layers(model, 8, parameters)
    args.adapter.mkdir(parents=True, exist_ok=True)
    config = {'fine_tune_type': 'lora', 'num_layers': 8, 'lora_parameters': parameters}
    (args.adapter / 'adapter_config.json').write_text(json.dumps(config), encoding='utf-8')
    training = TrainingArgs(batch_size=4, iters=args.steps, val_batches=9, steps_per_report=20,
                            steps_per_eval=40, steps_per_save=40, max_seq_length=384,
                            adapter_file=args.adapter / 'adapters.safetensors')
    train(model, optim.Adam(learning_rate=0.00005), dataset('train'), dataset('valid'), args=training, loss=decision_loss)


if __name__ == '__main__':
    main()
