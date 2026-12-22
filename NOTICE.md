# Scope and permissions

Civ6LowLoad ModKit is an independent community testing tool. It is not affiliated with, endorsed by, or supported by Firaxis Games, 2K, Take-Two Interactive or Valve. Names and trademarks belong to their respective owners.

The [MIT license](LICENSE) applies to original project materials. It grants no rights in the game, runtime, SDKs, saved games, third-party mods, trademarks or separately installed dependencies. This repository does not supply those assets.

The host loads the owner's local XP2 library outside the retail client. It uses build-specific calling conventions, internal function offsets, data layouts and save format knowledge. It stages temporary copies of required files. Multiplayer tests exchange operations on loopback. No publisher approval for those uses is claimed. The installation check identifies a supported file build, not license ownership.

Read the [Take-Two terms](https://www.take2games.com/legal/en-US/), the [game agreement](https://store.steampowered.com/eula/289070_eula_0) and the [Steam Subscriber Agreement](https://store.steampowered.com/subscriber_agreement/) as applicable. Restrictions on copying, reverse engineering, automation, unauthorized tools and use of content with generative AI may be relevant. Only use the tool where you have the necessary rights. Legal exceptions vary. If unsure, seek permission or legal advice before running. Do not use with online matches, account automation or model training. Do not send game content to model providers.

## 中文说明

本项目仅提供非官方测试工具。它根据特定游戏版本的内部接口、函数偏移和数据布局独立加载本机 XP2，在测试目录临时复制必要的运行文件。安装校验只能识别文件版本，不验证购买资格。项目没有取得针对该宿主的官方书面确认。

[Take-Two 服务条款](https://www.take2games.com/legal/zh-CN/)对复制、逆向工程、违规交互工具以及生成式 AI 使用设有限制。Steam 协议也对自动化交互设有限制。具体适用范围取决于许可、行为和当地法律。请只在有权进行的范围内测试，不要将游戏文件、游戏内容、个人存档、日志或数据库交给在线模型，不要将工具用于线上对局、账户自动化或训练模型。不能确认许可时，先向权利人或专业人士咨询。

## Separately installed software

The setup script installs psutil (BSD-3-Clause) and pywin32 (see its PSF license and component notices) from the Python package index. See the [psutil release](https://pypi.org/project/psutil/7.2.2/) and [pywin32 release](https://pypi.org/project/pywin32/312/). Python, Windows SDK and MSVC are provided separately under their own terms. No dependency wheels, SDK headers, game binaries or game scripts are distributed here.
