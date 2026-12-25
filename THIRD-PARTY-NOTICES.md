# Third-party components

The flashable image is a customized LibreELEC image, not an official LibreELEC release.

- **LibreELEC 12.2.1, Raspberry Pi 5 aarch64**: https://libreelec.tv/ and https://github.com/LibreELEC/LibreELEC.tv/tree/12.2.1. Its kernel, firmware, Kodi build and other system components are supplied unchanged in the official boot partition. Their respective licenses continue to apply. The upstream image SHA256 is recorded in build-manifest.json. Upstream source and package build recipes are available at the linked tagged repository.
- **Kodi 21.3**: https://github.com/xbmc/xbmc/tree/21.3-Omega, principally GPL-2.0-or-later, with component-specific licenses.
- **Estuary skin 4.0.0**: by phil65 and Ichabod Fletchman, included in the upstream image. SofaTV Shell is a modified copy. Changes: add-on identifier, name/version/provider attribution, and a simplified Home.xml that opens SofaTV. Existing attribution, COPYING/license resources, fonts, textures, and other windows are retained. The skin declares CC BY-SA 4.0 and GNU GPL v2; this directory is not covered by SofaTV's MIT license. Upstream: https://github.com/xbmc/xbmc/tree/21.3-Omega/addons/skin.estuary.
- **Segno 1.6.6** by Marcel Döring: BSD-3-Clause, https://github.com/heuer/segno. Vendored for offline QR generation, with license and distribution metadata under script.sofatv/resources/vendor. Wheel SHA256: 28c7d081ed0cf935e0411293a465efd4d500704072cdb039778a2ab8736190c7.

The custom source bundle includes all original SofaTV Python/XML/tools, the modified skin, and the Segno dependency. Desktop Ubuntu test binaries are not included in the image or source bundle. Synthetic channel names used in the preview are test data, not supplied channels or a subscription.

## Recording dependency added in 0.2.0

The image/source bundle also includes **FFmpeg Tools 12.2.0.3** from Team LibreELEC's official ARMv8/aarch64 add-on feed, unmodified except executable file permissions preserved for deployment. Download: https://addons.libreelec.tv/12.2.0/ARMv8/aarch64/tools.ffmpeg-tools/tools.ffmpeg-tools-12.2.0.3.zip. SHA256: `022db02237d0bf71a20baabbc82f3759bb3bbcd560429aeaafa8874436e10fb3`. It includes FFmpeg/ffprobe and a private x265 library; upstream component licenses continue to apply. The binary configuration enables GPL and version3 components; these binaries are not MIT-licensed. FFmpeg licensing: https://ffmpeg.org/legal.html. LibreELEC source/build recipes and patches: https://github.com/LibreELEC/LibreELEC.tv/tree/12.2.1/packages. Official tool build recipes: https://github.com/LibreELEC/LibreELEC.tv/tree/12.2.1/packages/addons/tools/ffmpeg-tools and https://github.com/LibreELEC/LibreELEC.tv/tree/12.2.1/packages/addons/addon-depends/ffmpegx.

SofaTV invokes FFmpeg as a separate process solely for HLS stream-copy recording. Its signed app update ZIP contains only the two SofaTV add-ons and does not contain or update FFmpeg Tools. `tools/fetch_ffmpeg.py` retrieves and verifies the exact upstream archive for Git checkouts.

## Replay input dependency added in 2.0

The system image/source bundle includes **InputStream Adaptive 21.5.22.1**, the unmodified LibreELEC ARMv8/aarch64 package corresponding to **InputStream Adaptive 21.5.22-Omega** by peak3d and Team Kodi. It supplies Kodi's live HLS playlist timeline, pause and seek interfaces for the existing local replay buffer. It is a separate GPL-2.0-or-later native add-on, not covered by SofaTV's MIT license. Package: https://addons.libreelec.tv/12.2.0/ARMv8/aarch64/inputstream.adaptive/inputstream.adaptive-21.5.22.1.zip. SHA256: `af998f0672d26464995014d26e4269dd28969b967184c3a970be92ccdedbd9b8`. Upstream source: https://github.com/xbmc/inputstream.adaptive/tree/21.5.22-Omega, commit `6c45643d7c11556c24d2f1d9300bf7a6b0d2a28b`. LibreELEC build recipes and patches: https://github.com/LibreELEC/LibreELEC.tv/tree/12.2.1/packages.

The package includes the native adaptive client and `libcdm_aarch64_loader.so`; it does not include Google's Widevine CDM. SofaTV's local replay uses unencrypted HLS and does not require a CDM download. Upstream component notices, including **Bento4** by Axiomatic Systems, remain applicable. Bento4 is available under GPL v2 or a commercial license; this distribution uses the GPL terms. Pinned Bento4 source: https://github.com/xbmc/Bento4/tree/1.6.0-641-3-Omega. Preserved license texts and component notices are in `licenses/inputstream.adaptive/`.

`tools/fetch_inputstream.py` restores only the exact verified package for Git checkouts. Image preparation verifies its version, complete file fingerprint and ARM64 ELF headers before adding its enabled Kodi database entry. App update ZIPs do not install or replace this system dependency.
