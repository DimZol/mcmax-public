# Third-party notices

mcmax is licensed under the GNU General Public License v3.0 or later (see `LICENSE`). It
contains code ported from the projects below. Their notices are reproduced as their licenses
require.

mcmax is not an official Minecraft product and is not approved by or associated with Mojang
or Microsoft. It ships no Minecraft assets: models and textures are read from the game, resource
packs and mods the user points it at.

## MiEx (BSD 3-Clause)

https://github.com/BramStoutProductions/MiEx

Ported: the block model baker (`core/mc_model.py`: elements, faces, rotations, UV), the entity
cube vertex tables and box UV of the built-in block entities (`core/entity.py`), and the bell and
banner geometry (`core/builtins.py`).

```
BSD 3-Clause License

Copyright (c) 2024, Bram Stout Productions

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## MiBlend (GPL-3.0)

https://github.com/Aspirata/MiBlend — by Aspirata and RonRai.

Ported: the Minecraft launcher locations used to find `client.jar` (`core/vanilla.py`), the
"Remove Double Faces" script (`core/blender_cleanup.py`, `_merge_double_faces`) and the
convention of the PBR control node group.

## MCprep (GPL-3.0)

https://github.com/Moo-Ack-Productions/MCprep — by TheDuckCow and contributors.

Ported: "Scale UV Faces" and the alpha test of "Select Alpha Faces"
(`core/blender_cleanup.py`).

## Data fetched at run time (not redistributed)

- **CEM Template Loader** vanilla entity models, by Ewan Howell (wynem,
  https://github.com/ewanhowell5195/wynem). Downloaded on request into the user's cache for
  game versions whose client jar the add-on cannot read models from; never bundled.
- **Modrinth** (https://modrinth.com): search results, project pictures and the files the user
  chooses to download.
