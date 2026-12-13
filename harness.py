# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Agent orchestration entrypoint.

The plan-execute-verify loop lives in ``ple.solve``; ``serve.py`` wires it
to the kit's WebSocket protocol via ``taskbridge``. This module re-exports
both so the repository root carries the conventional harness entrypoint.
"""

from ple.solve import solve
from serve import run

__all__ = ["run", "solve"]

if __name__ == "__main__":
    run()
