import SwiftUI

@main
struct Capcut2DaVinciApp: App {
    private let viewModel = AppViewModel()

    var body: some Scene {
        WindowGroup("Capcut2DaVinci") {
            ContentView(vm: viewModel)
        }
        .windowStyle(.titleBar)
        .defaultSize(width: 960, height: 660)
    }
}
