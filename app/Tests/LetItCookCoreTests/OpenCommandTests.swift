import Foundation
import Testing
@testable import LetItCookCore

/// `open "name"`: the line instant commands send for "open Safari" and
/// "open the Downloads folder" (src/letitcook/instant.py).
@Suite struct OpenCommandTests {
    @Test func parses() throws {
        #expect(CommandParser.parse("open \"Safari\"")?.command == .open(target: "Safari"))
        #expect(CommandParser.parse("open \"~/Projects\"")?.command == .open(target: "~/Projects"))
        #expect(CommandParser.parse("open \"\"")?.command == nil)
        #expect(CommandParser.parse("Open the app and click Send") == nil)  // prose
        let c = Command.open(target: "Safari")
        #expect(c.verb == "open" && c.isMutating && c.point == nil)
        var held = HeldState()
        #expect(try EventPlanner.plan(c, mapping: nil, held: &held).isEmpty)  // no input events
    }

    let home = "/Homes/me"
    let folders: Set<String> = ["/Homes/me", "/Homes/me/Downloads", "/Homes/me/Desktop", "/Homes/me/Projects", "/Applications"]
    let apps: [String: [String]] = [
        "/Applications": ["Safari.app", "Visual Studio Code.app", "Notes.txt"],
        "/System/Applications": ["System Settings.app", "Notes.app"],
        "/System/Applications/Utilities": ["Terminal.app"],
    ]

    func resolve(_ name: String) -> OpenTarget? {
        OpenTarget.resolve(name, home: home, isFolder: { folders.contains($0) }, list: { apps[$0] ?? [] })
    }

    @Test func resolvesFoldersAndApps() {
        #expect(resolve("downloads") == .folder(path: "/Homes/me/Downloads"))
        #expect(resolve("Desktop") == .folder(path: "/Homes/me/Desktop"))
        #expect(resolve("home") == .folder(path: "/Homes/me"))
        #expect(resolve("applications") == .folder(path: "/Applications"))
        #expect(resolve("~/Projects") == .folder(path: "/Homes/me/Projects"))
        #expect(resolve("~") == .folder(path: "/Homes/me"))
        #expect(resolve("safari") == .app(path: "/Applications/Safari.app"))
        #expect(resolve("visual studio code") == .app(path: "/Applications/Visual Studio Code.app"))
        #expect(resolve("System Settings") == .app(path: "/System/Applications/System Settings.app"))
        #expect(resolve("terminal.app") == .app(path: "/System/Applications/Utilities/Terminal.app"))
        #expect(resolve("Notes") == .app(path: "/System/Applications/Notes.app"))  // never Notes.txt
    }

    @Test func refusesFilesMissingThingsAndTraversal() {
        #expect(resolve("Nonexistent") == nil)
        #expect(resolve("") == nil)
        #expect(resolve("~/Projects/../../../etc") == nil)  // standardized, not a known folder
        #expect(resolve("/etc/passwd") == nil)  // only plain folders, never files
        #expect(resolve("~/Downloads/../Desktop") == .folder(path: "/Homes/me/Desktop"))
        #expect(resolve("Utilities/Terminal") == nil)  // app names have no slash
        #expect(resolve("~someone") == nil)
    }

    @Test func musicAndHomeHaveAnAppAndAFolder() {
        let root = "/System/Applications"
        func target(_ name: String) -> OpenTarget? {
            OpenTarget.resolve(name, home: home, isFolder: { folders.contains($0) || $0 == home + "/Music" },
                               list: { $0 == root ? ["Home.app", "Music.app", "Downloads.app"] : [] })
        }
        for name in ["Music", "music.app", "Music app", "MUSIC application"] {
            #expect(target(name) == .app(path: root + "/Music.app"))
        }
        #expect(target("Music folder") == .folder(path: home + "/Music"))
        #expect(target("Home") == .folder(path: home))
        #expect(target("home folder") == .folder(path: home))
        #expect(target("Home app") == .app(path: root + "/Home.app"))
        #expect(target("Downloads") == .folder(path: home + "/Downloads"))
        #expect(target("Downloads app") == .app(path: root + "/Downloads.app"))
        #expect(target("Downloads folder") == .folder(path: home + "/Downloads"))
        #expect(target("Applications folder") == .folder(path: "/Applications"))
    }

    @Test func duplicateFileNamesNeverSelectTheFirstInstall() {
        for query in ["Notes", "notes.app", "NoTeS App"] {
            let result = OpenTarget.resolve(query, home: home, isFolder: { _ in false },
                                            list: { apps[$0] ?? ($0 == home + "/Applications" ? ["NOTES.app"] : []) })
            #expect(result == nil)
        }
    }

    @Test func anExplicitFolderNeverFallsThroughToAnApp() {
        var reads = 0
        func target(_ name: String) -> OpenTarget? {
            OpenTarget.resolve(name, home: home, isFolder: { folders.contains($0) }, list: { _ in
                reads += 1
                return ["Projects.app", "Notes.app"]
            })
        }
        #expect(target("Projects folder") == .folder(path: home + "/Projects"))
        for invalid in ["Notes folder", ".. folder", ".hidden folder", "Notes.app folder", "Other/Projects folder"] {
            #expect(target(invalid) == nil)
        }
        #expect(reads == 0)
    }
}
