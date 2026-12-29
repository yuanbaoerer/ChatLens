"""Pinned host-side metadata only. Never ship the plugin binaries in the desktop app."""
SENSEVOICE_1_0_0 = dict(
    version='1.0.0', filename='Moect-SenseVoice-1.0.0.zip', size=212677862,
    sha256='bb4891c9a13745d2a99ec510d46b432c034feac129717111a41fd1e918a1429d',
    files={
        'NOTICE.txt': (1034, '65b5195fd547b7de69d3c72ee62211e39c62f456eabded03a33ade15df384849'),
        'licenses/SenseVoiceSmall.txt': (5306, '7dba975a2069691db4992b0592d70828b330d2f8a30a71450f4e152a554e84f8'),
        'licenses/conversion.txt': (71, '221c6df10b0931a5629adad671ea48fb7747e034c414b6d2bfa275bc3dd4ea17'),
        'licenses/onnxruntime-third-party.txt': (325054, '0e07b95f3a8d6230037707c5c4a2b554d12c4cb67369669ac255635528ffcee2'),
        'licenses/onnxruntime.txt': (1073, '2f07c72751aed99790b8a4869cf2311df85a860b22ded05fa22803587a48922c'),
        'licenses/sherpa-onnx.txt': (11358, 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'),
        'model.int8.onnx': (239233841, 'c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51'),
        'plugin.json': (37, '108eeac491eeb6ff62937690426f34313d8d3155f1d57b963f48e9d23f489c78'),
        'runtime/linux-arm64/libonnxruntime.so': (34606912, 'cfc800d4438f15e8d9017521326776ca7117d8783cb847ccccc2fc61ac4d540f'),
        'runtime/linux-arm64/libsherpa-onnx-c-api.so': (4613032, '1be01a1a5c0420e32a81011222e771fc35fa5e8d8cce951281d769d849296cab'),
        'runtime/linux-x64/libonnxruntime.so': (27026609, '4b3607aebd1784b26b6f9b20e4bd974c7ab8287043e4d095cb7d2cb40b5e566e'),
        'runtime/linux-x64/libsherpa-onnx-c-api.so': (5120672, 'e50ae8bca4db52b7be04f56f8ac1502b940ca124a26fac0d48d8cef7fc9823d4'),
        'runtime/mac-universal/libonnxruntime.dylib': (61285328, 'a682751380e70ed45aa5ae4e9511e2017d49018b5d2bf0aa4914e328d320de81'),
        'runtime/mac-universal/libsherpa-onnx-c-api.dylib': (8684584, '6736ddb0aef390b09679b1de4811eb273bf550557f13d2fecec6e7df079a1eb7'),
        'runtime/win-x64/onnxruntime.dll': (17799168, '7f66f939a881baf4f46a2216496798edf4a1429878b646d12674aa62f27d8a25'),
        'runtime/win-x64/sherpa-onnx-c-api.dll': (4605952, '2729a0da3fbd20fb4e14e157f7cc0e00af848b55f04121319d445c138aeba214'),
        'tokens.txt': (315894, 'f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc'),
        'worker.py': (7257, 'd88d2427750bc4f7848eb827021c21701d7f5ce577a672901aedc4d230d74827'),
    },
)

# Offline ZIP installs predate signed receipts. Keep their audited metadata
# when selecting a newer default so an app upgrade can still verify them.
SENSEVOICE = SENSEVOICE_1_0_0
OFFLINE_PACKAGES = {'sensevoice': {SENSEVOICE_1_0_0['version']: SENSEVOICE_1_0_0}}
