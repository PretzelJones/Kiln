import SwiftUI
import SpriteKit

@main
struct SampleGameApp: App {
    var body: some Scene {
        WindowGroup {
            SpriteView(scene: HeroScene(size: CGSize(width: 320, height: 240)))
                .ignoresSafeArea()
        }
    }
}

/// Plays the Kiln hero idle animation from the `hero_idle` sprite atlas.
final class HeroScene: SKScene {
    override func didMove(to view: SKView) {
        backgroundColor = SKColor(red: 0.11, green: 0.11, blue: 0.14, alpha: 1)
        let atlas = SKTextureAtlas(named: "hero_idle")
        let frames = atlas.textureNames.sorted().map { atlas.textureNamed($0) }
        frames.forEach { $0.filteringMode = .nearest }
        guard let first = frames.first else { return }
        let hero = SKSpriteNode(texture: first)
        hero.setScale(4)
        hero.position = CGPoint(x: size.width / 2, y: size.height / 2)
        addChild(hero)
        hero.run(.repeatForever(.animate(with: frames, timePerFrame: 0.16)))
    }
}
