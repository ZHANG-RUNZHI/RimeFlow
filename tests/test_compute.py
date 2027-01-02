"""GPU selection must degrade to a usable CPU scorer before any typing."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import compute
from core.conditional import WordScorer


class ComputeTests(unittest.TestCase):
    def test_preference_wins_without_driver_probe(self):
        with patch.object(compute, "_memory") as probe:
            self.assertEqual(compute.select_backend(Path("unused"),True), ("cpu",""))
            probe.assert_not_called()

    def test_low_vram_or_no_driver(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"llama_cpp/lib").mkdir(parents=True)
            weights=root/"demo.gguf"
            for name in ["cublas64_13.dll","cublasLt64_13.dll","cudart64_13.dll",
                         "llama_cpp/lib/ggml-cuda.dll",weights.name]:
                (root/name).touch()
            with patch.object(sys,"platform","win32"), patch.object(compute,"CUDA_LIBS",root), \
                 patch.object(compute,"CUDA_RUNTIME",root), patch.object(compute,"_memory",return_value=100) as mem, \
                 patch.object(compute,"_cuda_ready",return_value=False) as probe:
                self.assertEqual(compute.select_backend(weights,False),("cpu","low_vram"))
                probe.assert_not_called()
                mem.return_value=4096
                self.assertEqual(compute.select_backend(weights,False),("cpu","driver_unavailable"))
                mem.side_effect=OSError()
                self.assertEqual(compute.select_backend(weights,False),("cpu","cuda_unavailable"))

    def init_scorer(self, module):
        with patch("core.conditional.model_file",return_value=Path("model.gguf")), \
             patch("core.conditional.select_backend",return_value=("cuda","")), \
             patch.dict(sys.modules,{"llama_cpp":module}):
            return WordScorer("qwen2.5:0.5b")

    def test_load_failure_retries_on_cpu(self):
        module=Mock()
        module.Llama.side_effect=[RuntimeError("out of memory"),Mock()]
        scorer=self.init_scorer(module)
        self.assertEqual([call.kwargs["n_gpu_layers"] for call in module.Llama.call_args_list],[-1,0])
        self.assertEqual((scorer.device,scorer.fallback),("cpu","gpu_load_failed"))
        self.assertFalse(module.Llama.call_args.kwargs["offload_kqv"])
        scorer.close()

    def test_gpu_single_host_thread_and_cpu_only_wheel(self):
        module=Mock()
        scorer=self.init_scorer(module)
        self.assertEqual((scorer.device,scorer.threads),("cuda",1))
        self.assertEqual(module.Llama.call_args.kwargs["n_gpu_layers"],-1)
        scorer.close()
        module.llama_supports_gpu_offload.return_value=False
        scorer=self.init_scorer(module)
        self.assertEqual(scorer.device,"cpu")
        self.assertEqual(module.Llama.call_args.kwargs["n_gpu_layers"],0)
        scorer.close()
