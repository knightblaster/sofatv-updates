# InputStream Adaptive dependency notices

SofaTV redistributes Team LibreELEC's unmodified ARM64 InputStream Adaptive
21.5.22.1 binary package, including its CDM loader helper. It does not distribute
Google's Widevine CDM. These components retain their upstream licenses and are
not covered by SofaTV's MIT license.

The original binary archive contains no license text files. This directory
preserves the unmodified license notices from its matching public source:

- `upstream/LICENSE.md` and `upstream/LICENSES/`: InputStream Adaptive
  21.5.22-Omega, by peak3d, Team Kodi and the credited component authors.
  Source: https://github.com/xbmc/inputstream.adaptive/tree/21.5.22-Omega,
  commit `6c45643d7c11556c24d2f1d9300bf7a6b0d2a28b`.
  Source archive SHA256:
  `8c9132597fc5d047657f10873c09f9f6837b73f140b7a59b8d72929d37fc79f2`.
- `Bento4/Documents/LICENSE.txt`: Bento4 by Axiomatic Systems, distributed
  under the GPL v2 terms described in that file. Source:
  https://github.com/xbmc/Bento4/tree/1.6.0-641-3-Omega.
  Source archive SHA256:
  `a9b231b63159b3a4d9e47c5328b476308852bf092ccb9ce98f7cf46a386465ce`.

The binary package URL and SHA256 are pinned in `tools/fetch_inputstream.py`
and `THIRD-PARTY-NOTICES.md`. LibreELEC's corresponding build recipes and
patches are available at
https://github.com/LibreELEC/LibreELEC.tv/tree/12.2.1/packages.
The image also preserves these notices under
`/storage/.config/sofatv/licenses/inputstream.adaptive/`.
