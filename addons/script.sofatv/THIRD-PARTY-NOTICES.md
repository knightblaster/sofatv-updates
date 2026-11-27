# Third-party components

The flashable image is a customized LibreELEC image, not an official LibreELEC release.

- **LibreELEC 12.2.1, Raspberry Pi 5 aarch64**: https://libreelec.tv/ and https://github.com/LibreELEC/LibreELEC.tv/tree/12.2.1. Its kernel, firmware, Kodi build and other system components are supplied unchanged in the official boot partition. Their respective licenses continue to apply. The upstream image SHA256 is recorded in build-manifest.json. Upstream source and package build recipes are available at the linked tagged repository.
- **Kodi 21.3**: https://github.com/xbmc/xbmc/tree/21.3-Omega, principally GPL-2.0-or-later, with component-specific licenses.
- **Estuary skin 4.0.0**: by phil65 and Ichabod Fletchman, included in the upstream image. SofaTV Shell is a modified copy. Changes: add-on identifier, name/version/provider attribution, and a simplified Home.xml that opens SofaTV. Existing attribution, COPYING/license resources, fonts, textures, and other windows are retained. The skin declares CC BY-SA 4.0 and GNU GPL v2; this directory is not covered by SofaTV's MIT license. Upstream: https://github.com/xbmc/xbmc/tree/21.3-Omega/addons/skin.estuary.
- **Segno 1.6.6** by Marcel Döring: BSD-3-Clause, https://github.com/heuer/segno. Vendored for offline QR generation, with license and distribution metadata under script.sofatv/resources/vendor. Wheel SHA256: 28c7d081ed0cf935e0411293a465efd4d500704072cdb039778a2ab8736190c7.

The custom source bundle includes all original SofaTV Python/XML/tools, the modified skin, and the Segno dependency. Desktop Ubuntu test binaries are not included in the image or source bundle. Synthetic channel names used in the preview are test data, not supplied channels or a subscription.
