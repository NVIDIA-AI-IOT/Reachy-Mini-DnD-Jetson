# Reachy-Mini-DnD-Jetson

Play a Dungeons & Dragons–inspired adventure with **Reachy Mini as your
Dungeon Master**. One to five players share a browser table, explore
Blackthorn Keep and race to recover its treasure.

Describe an action in chat and Reachy asks for a roll when the outcome is
uncertain. Hermes Agent uses [Nemotron 3.5 Bolt E4B Q4_K_M](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB)
to interpret the action and narrate the result. The Python game engine rolls
the dice and tracks each hero’s health, position and rewards.

Everything runs locally on **Jetson Orin Nano 8 GB**. A CUDA build of
llama.cpp serves Nemotron. Kokoro generates speech, and Reachy moves its
head and antennas as it tells the story.

![Two players take turns rolling the D20 as Reachy Mini narrates their adventure on Jetson Orin Nano](docs/images/reachy-mini-demo.gif)

## External materials

NOTICE AND DISCLAIMER: This software automatically retrieves, accesses or interacts with external materials. Those retrieved materials are not distributed with this software and are governed solely by separate terms, conditions and licenses. You are solely responsible for finding, reviewing and complying with all applicable terms, conditions, and licenses, and for verifying the security, integrity and suitability of any retrieved materials for your specific use case. This software is provided "AS IS", without warranty of any kind. The author makes no representations or warranties regarding any retrieved materials, and assumes no liability for any losses, damages, liabilities or legal consequences from your use or inability to use this software or any retrieved materials. Use this software and the retrieved materials at your own risk.

## Quick start

Preview the game with Git and Python 3.12 on Linux. This mode uses prepared
narration and action buttons. You can try it without a robot, model or test
dependencies.

```bash
git clone https://github.com/NVIDIA-AI-IOT/Reachy-Mini-DnD-Jetson.git reachy-dnd-chat
cd reachy-dnd-chat
python3 scripts/check-setup.py --mode ui
DND_NARRATOR=scripted DND_SPEECH=0 python3 app.py --host 127.0.0.1 --port 8791
```

Open [localhost:8791](http://127.0.0.1:8791), choose your heroes, and select an
action. Click the die to confirm a proposed check. Press **Ctrl+C** to stop.

## Jetson and Reachy setup

The documented setup targets JetPack 7.2, CUDA 13.2, cuDNN 9 and Python 3.12.
Start with the [Jetson guide](docs/jetson-setup.md) to prepare Nemotron and
Hermes, then follow the instructions for your robot.

| Robot | Connection | Setup |
| --- | --- | --- |
| Reachy Mini Lite | USB | [Install speech and connect the Lite](docs/jetson-setup.md#3-prepare-kokoro-and-the-reachy-sdk) |
| Reachy Mini Wireless | Local network | [Connect and match the SDK to the robot](docs/wireless-setup.md) |

After configuring `.env` and starting the robot daemon, launch the native game
from the repository root.

```bash
python3 scripts/check-setup.py --mode robot
./scripts/start.sh
```

Open [localhost:8790](http://127.0.0.1:8790) or `http://<jetson-ip>:8790`
on the same network. For text-only chat, set `DND_SPEECH=0` in `.env`
and use `--mode chat` for the setup check.

**All browsers share one table.** The game has no login. Use it on a trusted,
attended LAN or set `DND_HOST=127.0.0.1` for local access. Restarting clears
the adventure. Run `./scripts/stop.sh` to stop the native game and model
while leaving the robot daemon running.

## Gameplay

1. Open **Players**, enter names and select **Start adventure**. Choose a
   Fighter, Rogue or Wizard while Reachy introduces the adventure.
2. Ask a question, describe an action or choose a suggestion. Questions are
   free. To confirm a pending check, click the **D20** or type **roll dice**
   in Hermes mode.
3. Move through the gate, courtyard, bridge and rune chamber to reach the
   treasure room. Success advances your hero. A setback costs 1 HP and
   leaves you at the obstacle. Play passes to the next active hero.
4. Win the final check to claim treasure, or escape empty-handed. Each hero
   starts with 3 HP and retreats at zero.

![Adventure map, player miniatures, Dungeon Master chat, and an animated twenty-sided die](docs/images/gameplay.png)

| Hero | Class ability |
| --- | --- |
| Fighter | +4 to fighting and physical challenges |
| Rogue | +5 to sneaking and picking locks |
| Wizard | One +7 spell per adventure and +2 to other magical checks |

Once everyone finishes, treasure winners rank by fewest rolls, most HP left,
then highest final roll total. Exact ties share the win. If nobody finds
treasure, nobody wins.

Use **Sound** to choose Reachy or a USB speaker connected to the Jetson.
**New Adventure** cancels narration and resets the table. Your speaker choice
persists.

## Optional features and development

- [Speech setup](docs/speech-setup.md) covers voice files, audio selection and recovery.
  Wireless users can also enable [face tracking](docs/wireless-setup.md#optional-background-face-tracking).
- [Gameplay skills](docs/gameplay-skills.md) explains how Hermes interprets
  requests and how the game checks replies before display and speech.
- [OpenShell](docs/openshell.md) runs the game and Hermes with restricted
  access to the model and robot. Use the [session guide](docs/openshell-session.md)
  for startup and shutdown. Only one service should control Reachy at a time.
- [Agent missions](missions/README.md) is a separate OpenShell example with
  simulated motion, speech and session state.
- See the [developer reference](docs/reference.md) for settings, APIs and
  logs, or the [setup skill](skills/reachy-mini-setup/SKILL.md) for assisted installation.

## License and contributions

Original project source is licensed under [Apache-2.0](LICENSE). Read
[NOTICE](NOTICE) and [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) for
third-party code, generated bindings, assets, separately installed dependencies,
and model terms. Model weights and third-party software do not inherit the
application's license. Essential license texts are consolidated in
[`LICENSES/`](LICENSES/); detailed review evidence is maintained separately
from the public source tree.

This is a compact, independently implemented tabletop adventure demo. Names of
third-party products are not a statement of sponsorship or endorsement, and
the software license does not grant rights to their trademarks.

See [CONTRIBUTING.md](CONTRIBUTING.md) and the
[Code of Conduct](CODE_OF_CONDUCT.md) for participation,
[MAINTAINERS.md](MAINTAINERS.md) for repository ownership,
[SECURITY.md](SECURITY.md) for private vulnerability reporting, and
[release preparation](docs/releasing.md) for release scope and review evidence.
