extends SceneTree
# Loads every pulled Kiln asset the way a game would and prints what Godot sees.
func _init():
	var sf: SpriteFrames = load("res://assets/kiln/sprites/hero_idle_frames.tres")
	print("SpriteFrames hero_idle: anims=", sf.get_animation_names(), " frames=", sf.get_frame_count("default"), " fps=", sf.get_animation_speed("default"), " loop=", sf.get_animation_loop("default"), " frame0=", sf.get_frame_texture("default", 0).region)
	var tex: Texture2D = load("res://assets/kiln/sprites/hero_idle.png")
	print("Texture hero_idle.png: ", tex.get_width(), "x", tex.get_height())
	print("Default 2D filter (0 = nearest): ", ProjectSettings.get_setting("rendering/textures/canvas_textures/default_texture_filter"))
	for n in ["jump", "hit", "coin", "coin_pickup"]:
		var w: AudioStreamWAV = load("res://assets/kiln/audio/sfx/%s.wav" % n)
		print("SFX ", n, ": AudioStreamWAV ", snapped(w.get_length(), 0.001), "s loop_mode=", w.loop_mode)
	var m: AudioStreamOggVorbis = load("res://assets/kiln/audio/music/cave_ambience.ogg")
	print("Music cave_ambience: AudioStreamOggVorbis loop=", m.loop, " length=", m.get_length(), "s")
	var scene: PackedScene = load("res://assets/kiln/models/treasure_chest.glb")
	var root = scene.instantiate()
	var players = root.find_children("*", "AnimationPlayer", true, false)
	var meshes = root.find_children("*", "MeshInstance3D", true, false)
	print("Model treasure_chest.glb: meshes=", meshes.size(), " skeletons=", root.find_children("*", "Skeleton3D", true, false).size(), " animations=", players[0].get_animation_list() if players.size() > 0 else [])
	root.free()
	quit()
