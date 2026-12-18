"""Provision inference dependencies using only the running bot's interpreter."""
from importlib import metadata, util
from pathlib import Path
import subprocess
import sys


CODEC = Path(__file__).resolve().parents[2] / 'data/irodori_tts/codec-deps'
# dacvae and descript-audiotools 0.7.2 require protobuf <3.20, unlike ONNX Runtime.
# Install their other runtime dependencies with the bot's normal resolver.
PACKAGES = ['argbind>=0.3.7', 'einops', 'numpy', 'huggingface-hub', 'pyloudnorm',
            'importlib-resources', 'scipy', 'julius', 'ffmpy', 'ipython', 'rich',
            'matplotlib', 'librosa', 'pystoi', 'torch-stoi', 'flatten-dict', 'markdown2',
            'randomname', 'tensorboard','fastapi>=0.115', 'pydantic>=2', 'uvicorn', 'accelerate>=1.10',
            'peft>=0.18', 'transformers>=5.12.1,<6', 'torchdata>=0.11', 'torchcodec>=0.10,<0.11',
            'sentencepiece>=0.2', 'safetensors>=0.7', 'soundfile>=0.12.1',
            'pyyaml>=6', 'tqdm>=4.67.3', 'audioop-lts; python_version >= "3.13"']
SOURCES = [
    'dacvae @ https://github.com/facebookresearch/dacvae/archive/414c20785fc3a28373073ea8ef7a1316eeeaca6e.zip',
    'silentcipher @ https://github.com/SesameAILabs/silentcipher/archive/d46d7d0893a583d8968ab3a6626e2289faec9152.zip',
]


def pip(*args):
    # Use pip's byte counters even with redirected stdout. Old pip lacks raw mode.
    try:
        from pip._internal.cli.cmdoptions import progress_bar
        progress = ['--progress-bar', 'raw'] if 'raw' in progress_bar().choices else []
    except (ImportError, AttributeError, TypeError):
        progress = []
    subprocess.run([sys.executable, '-I', '-m', 'pip', 'install', '--disable-pip-version-check',
                    '--no-input', *progress, *args], check=True)


def version(package):
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return ''


def provision(device):
    if device not in ('cuda', 'cpu'):
        raise ValueError('Invalid device')
    print('IRODORI_STAGE check', flush=True)
    if util.find_spec('pip') is None:
        subprocess.run([sys.executable, '-I', '-m', 'ensurepip'], check=True)
    wheel = 'cu128' if device == 'cuda' else 'cpu'
    torch, audio = version('torch'), version('torchaudio')
    # Keep a working newer torch pair, including CUDA builds usable for CPU inference.
    if not (torch and torch == audio and tuple(map(int, torch.split('.')[:2])) >= (2, 10)
            and (device == 'cpu' or '+cu' in torch)):
        print('IRODORI_STAGE torch', flush=True)
        pip('--extra-index-url', 'https://download.pytorch.org/whl/' + wheel,
            'torch==2.10.0+' + wheel, 'torchaudio==2.10.0+' + wheel)
    packages = PACKAGES + [spec for spec in SOURCES[1:] if not version(spec.split()[0])]
    print('IRODORI_STAGE dependencies', flush=True)
    pip(*packages)
    installed = {d.name: d.version for d in metadata.distributions(path=[str(CODEC)])}
    if not (installed.get('dacvae') == '1.0.0' and installed.get('protobuf') == '3.19.6'
            and installed.get('descript-audiotools') == '0.7.2'):
        pip('--target', str(CODEC), '--upgrade', '--no-deps', SOURCES[0],
            'descript-audiotools==0.7.2', 'protobuf==3.19.6')
    print('IRODORI_STAGE verify', flush=True)
    verify(device)


def verify(device):
    check = (f'import sys; sys.path.insert(0, {str(CODEC)!r}); '
             'import torch, torchaudio, torchdata, transformers, peft, accelerate, '
             'fastapi, uvicorn, soundfile, sentencepiece, safetensors, pydub; from dacvae import DACVAE')
    if device == 'cuda':
        check += '; torch.zeros(1, device="cuda"); torch.cuda.synchronize()'
    subprocess.run([sys.executable, '-I', '-c', check], check=True)
    print('Irodori-TTS dependencies ready', sys.executable)


if __name__ == '__main__':
    provision(sys.argv[1])
