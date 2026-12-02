# ruff: noqa: E501  (the subgenre table is data; long definitions stay on one line)
"""Write fortnite_taxonomy.yaml: Epic's 13 Discover genres as families, our subgenres as genres.

The subgenre list and definitions are the ones signed off for the Fortnite demo on 2026-11-12
(the "Fortnite island tag list" doc). Run: python experiments/fortnite-jev-check/make_taxonomy.py
"""

from pathlib import Path

import yaml

FAMILIES = [
    (
        "battle_royale",
        "Battle Royale",
        "Players drop into a shrinking map and fight until one player or team remains, or practise a slice of that endgame.",
        [
            ("br_classic", "Classic BR", "Drop in, loot, last player or team alive wins."),
            ("zone_wars", "Zone Wars", "Late-game storm circles only, fast repeat rounds."),
            (
                "reload_scrims",
                "Reload and scrims",
                "Competitive practice lobbies with respawn or cup rules.",
            ),
        ],
    ),
    (
        "shooter",
        "Shooter",
        "Gunfights against other players or computer enemies are the central loop, outside a battle-royale storm.",
        [
            ("team_deathmatch", "Team deathmatch", "Two teams, respawn, most eliminations wins."),
            (
                "gun_game_ffa",
                "Gun game and free-for-all",
                "Everyone against everyone, often cycling weapons.",
            ),
            (
                "build_fights_1v1",
                "1v1 and build fights",
                "Duels with building, picked for practice.",
            ),
            ("box_fights", "Box fights", "Close-range fights inside small built boxes."),
            ("aim_edit_training", "Aim and edit training", "Solo drills, no opponent needed."),
            ("pve_shooter", "PvE shooter", "Shooting computer enemies, usually co-op."),
        ],
    ),
    (
        "simulation_tycoon",
        "Simulation & Tycoon",
        "A number or a base grows through repeated actions, purchases and upgrades; earning and spending drive play.",
        [
            ("tycoon", "Tycoon", "Build a base that earns money, buy the next piece."),
            ("incremental", "Incremental", "Repeat one action to grow a number, then rebirth."),
            (
                "steal_defend",
                "Steal and defend",
                "Collect earners, raid other players, protect yours.",
            ),
            ("idle", "Idle", "Progress mostly while waiting or away."),
            ("vehicle_sim", "Vehicle sim", "Driving or flying as the activity, no race."),
            ("sandbox", "Sandbox", "Free building or experimenting, no goal."),
        ],
    ),
    (
        "deathrun_platformer",
        "Deathrun & Platformer",
        "Jumping, climbing and movement across obstacle courses or levels is the central challenge.",
        [
            ("classic_deathrun", "Classic deathrun", "Numbered levels of traps and jumps."),
            ("tower_climb", "Tower climb", "One tall climb, falling costs progress."),
            ("trick_shot_course", "Trick-shot course", "Levels cleared by landing a shot."),
            ("runner_slide", "Runner and slide", "Speed and movement, including chase modes."),
        ],
    ),
    (
        "horror",
        "Horror",
        "Fear and threat drive play: being hunted, escaping, surviving or exploring something frightening.",
        [
            ("escape_horror", "Escape horror", "Solve and flee while being hunted."),
            (
                "extraction_horror",
                "Extraction horror",
                "Go in, collect to a quota, get out, upgrade.",
            ),
            ("hide_survive", "Hide and survive", "Hide from a hunter until time runs out."),
            ("story_horror", "Story horror", "Linear scares with a plot, played once."),
        ],
    ),
    (
        "party_minigames",
        "Party & Mini Games",
        "Short social rounds with simple rules, chaos or hidden roles, played with or against a group.",
        [
            ("last_one_standing", "Last one standing", "One arena, random chaos, one winner."),
            ("minigame_collection", "Minigame collection", "A rotation of short different games."),
            ("hidden_role", "Hidden role", "Secret killer or impostor among players."),
            ("prop_hunt", "Prop hunt", "Hiders disguise as objects, seekers find them."),
            (
                "quiz",
                "Quiz",
                "Answer questions to stay in (music quizzes belong to Music & Rhythm).",
            ),
        ],
    ),
    (
        "adventure_rpg",
        "Adventure & RPG",
        "Exploring, fighting and growing a character through quests, gear, levels or bosses.",
        [
            ("action_rpg", "Action RPG", "Fight, level up, collect gear."),
            ("boss_rush", "Boss rush", "Fights against large bosses are the content."),
            ("story_adventure", "Story adventure", "Follow a plot through set scenes."),
            ("exploration", "Exploration", "Roam and discover, low pressure."),
        ],
    ),
    (
        "roleplaying_social",
        "Roleplaying & Social",
        "Acting out roles, hanging out, chatting or dressing up with other players is the point.",
        [
            ("life_roleplay", "Life roleplay", "Town or city, pick a job, act it out."),
            ("hangout", "Hangout", "Talk and emote, no goal."),
            ("dress_up", "Dress-up", "Outfit contests and voting."),
        ],
    ),
    (
        "survival",
        "Survival",
        "Staying alive against enemies, the environment or other players for as long as possible.",
        [
            ("wave_survival", "Wave survival", "Hold out against rounds of enemies."),
            ("open_world_survival", "Open-world survival", "Gather, craft, stay alive over time."),
            ("one_vs_all", "1 vs all", "One powerful player against everyone else."),
        ],
    ),
    (
        "strategy",
        "Strategy",
        "Planning, positioning and resource decisions decide the outcome more than reflexes.",
        [
            ("tower_defense", "Tower defense", "Place defenders to stop a path of enemies."),
            ("base_pvp", "Base PvP", "Teams build or hold bases and raid each other."),
            ("board_card", "Board and card", "Turn-based tabletop games."),
        ],
    ),
    (
        "sports_racing",
        "Sports & Racing",
        "A real sport's rules, a race to the line, or vehicle stunts.",
        [
            ("racing", "Racing", "First across the line."),
            ("sports", "Sports", "A real sport's rules."),
            ("stunt_ramp", "Stunt and ramp", "Launch vehicles for distance or spectacle."),
        ],
    ),
    (
        "music_rhythm",
        "Music & Rhythm",
        "Music is the mechanic or the content: playing in time, naming songs, or watching a show.",
        [
            ("rhythm_play", "Rhythm play", "Hit inputs in time with music."),
            ("music_quiz", "Music quiz", "Name the song or sound."),
            ("concert", "Concert", "Watch or perform music, no scoring."),
        ],
    ),
    (
        "roguelike",
        "Roguelike",
        "Each run starts fresh; random rewards or upgrades between rooms or areas change the next attempt.",
        [
            (
                "run_based_action",
                "Run-based action",
                "Fresh run each time, random upgrades, fight through.",
            ),
            (
                "run_based_survival",
                "Run-based survival",
                "Fresh run each time, last as long as possible.",
            ),
        ],
    ),
]

TAGS = [
    (
        "players_co_op",
        "Co-op",
        "players",
        "Players team up against computer-controlled enemies or a shared challenge.",
    ),
    (
        "players_team_vs_team",
        "Team vs team",
        "players",
        "Players are split into teams that compete against each other.",
    ),
    (
        "progress_rebirth",
        "Rebirth or prestige",
        "progress",
        "Players can reset their progress in exchange for a lasting boost or multiplier.",
    ),
    (
        "progress_collection",
        "Collection",
        "progress",
        "Collecting a set of items, pets or characters is an ongoing goal.",
    ),
]


def build() -> dict:
    families = []
    for fid, name, definition, subs in FAMILIES:
        families.append(
            {
                "id": fid,
                "display_name": name,
                "definition": definition,
                "genres": [
                    {
                        "id": gid,
                        "display_name": label,
                        "family": fid,
                        "definition": text,
                        "inclusion_criteria": [
                            f"The island's main repeated activity is: {text[0].lower() + text[1:]}"
                        ],
                        "exclusion_notes": [
                            "Judge what players do most of a session; theme, title words and creator tags alone are not enough."
                        ],
                        "example_games": ["(not read by the model)"],
                        "primary_eligible": True,
                    }
                    for gid, label, text in subs
                ],
            }
        )
    tags = [
        {
            "id": tid,
            "label": label,
            "category": cat,
            "definition": text,
            "evidence_class": "documentary",
            "preferred_evidence": ["store_metadata"],
            "allowed_evidence": ["store_metadata", "gameplay_image", "gameplay_clip"],
            "instructions": "The island page text is the creator's own description: a source claim, not a confirmed fact.",
        }
        for tid, label, cat, text in TAGS
    ]
    return {
        "version": "fortnite-demo-1",
        "tag_states": ["present", "absent", "insufficient_evidence", "conflicting_evidence"],
        "genre_families": families,
        "tags": tags,
    }


if __name__ == "__main__":
    out = Path(__file__).with_name("fortnite_taxonomy.yaml")
    out.write_text(yaml.safe_dump(build(), sort_keys=False, allow_unicode=True, width=100))
    print(f"Wrote {out}")
