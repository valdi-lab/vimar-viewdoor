# Third-party notices

This integration depends on **quii-helper 0.9.0**, by the quii-helper contributors,
licensed under the MIT License: https://github.com/xaer981/quii-helper.

quii-helper builds the live-open packet with the same channel and stream fields
as Vimar View Door Android V2.2.11; up to quii-helper 0.2.0 the integration set
them through its own adapter. No vendor application code, binaries,
credentials, keys or artwork are included in this distribution.

`custom_components/vimar_viewdoor/archive.py` contains code ported from
quii-helper commit 9e648724754b10b282568662e3600be5859916e8
(`protocols/tcp/archive/packets.py`, `protocols/tcp/archive/download.py` and the
JPEG part of `media/archive/frames.py`), under the same MIT notice.

The quii-helper MIT notice follows:

MIT License

Copyright (c) 2026 quii-helper contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## antnic/ha-vimar-view-door

The door/gate release in `custom_components/vimar_viewdoor/gate.py` is ported
from **ha-vimar-view-door** by antnic (https://github.com/antnic/ha-vimar-view-door,
commit 0365d853), licensed under the MIT License. The packet layout and command
order are kept byte-identical; `tests/fixtures/antnic_unlock.json` records the
original output used by the regression tests. Its MIT notice follows:

MIT License

Copyright (c) 2026 antnic

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
