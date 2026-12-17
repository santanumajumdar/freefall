import AppKit
import Foundation
import SwiftUI

struct AutomationSnapshot {
    struct TriggerItem: Identifiable, Codable {
        var id: String
        var kind: String
        var target: String
        var action: String
        var enabled: Bool
    }
    struct PlanItem: Identifiable {
        var id: String
        var goal: String
        var status: String
        var done: Int
        var total: Int
    }
    struct DraftItem: Identifiable, Codable {
        var id: String
        var channel: String
        var to: String
        var subject: String
        var body: String
        var status: String
    }
    struct MacroItem: Identifiable, Codable {
        var name: String
        var steps: [String]
        var description: String
        var id: String { name }
    }
    struct SkillItem: Identifiable, Codable {
        var key: String
        var app: String
        var intent: String
        var strategy: String
        var success_count: Int
        var id: String { key }
    }
    struct ForgedToolItem: Identifiable, Codable {
        var name: String
        var description: String
        var runs: Int
        var id: String { name }
    }
    struct CouncilItem: Identifiable {
        var id: String
        var goal: String
        var status: String
        var verdict: String
    }

    var triggers: [TriggerItem] = []
    var plans: [PlanItem] = []
    var drafts: [DraftItem] = []
    var macros: [MacroItem] = []
    var skills: [SkillItem] = []
    var forgedTools: [ForgedToolItem] = []
    var councilRuns: [CouncilItem] = []
    var memoryEntities: Int = 0
    var memoryEpisodes: Int = 0
    var improveRatePct: Double = 100.0
    var policy: [String: String] = [:]
}

final class AutomationsModel: ObservableObject {
    @Published private(set) var snapshot = AutomationSnapshot()
    private let work = DispatchQueue(label: "ai.freefall.automations")
    private var homeDir: URL { FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".freefall") }

    static let policyCategories: [(key: String, label: String)] = [
        ("files_organize", "Organize user folders"),
        ("browser_read", "Read Chrome tabs & pages"),
        ("headless_browse", "Background headless Chrome"),
        ("sandbox_readonly", "Inspect folders & Spotlight search"),
        ("sandbox_write", "Sandbox Python / CSV / PDF output"),
        ("draft_send", "Open approved email drafts"),
        ("mcp_mutating", "External MCP tool actions"),
        ("tool_forge", "Synthesize & test custom tools"),
        ("council_run", "Multi-agent Research Council"),
    ]
    static let policyTiers = ["auto_allow", "batch_confirm", "always_ask"]

    func refresh() {
        let dir = homeDir
        work.async { [weak self] in
            let snap = Self.load(from: dir)
            DispatchQueue.main.async { self?.snapshot = snap }
        }
    }

    func toggleTrigger(_ id: String, enabled: Bool) {
        let file = homeDir.appendingPathComponent("triggers.json")
        work.async { [weak self] in
            guard let data = try? Data(contentsOf: file),
                  var list = try? JSONDecoder().decode([AutomationSnapshot.TriggerItem].self, from: data) else { return }
            for i in list.indices where list[i].id == id { list[i].enabled = enabled }
            if let out = try? JSONEncoder().encode(list) { try? out.write(to: file, options: .atomic) }
            self?.refresh()
        }
    }

    func deleteTrigger(_ id: String) {
        let file = homeDir.appendingPathComponent("triggers.json")
        work.async { [weak self] in
            guard let data = try? Data(contentsOf: file),
                  var list = try? JSONDecoder().decode([AutomationSnapshot.TriggerItem].self, from: data) else { return }
            list.removeAll { $0.id == id }
            if let out = try? JSONEncoder().encode(list) { try? out.write(to: file, options: .atomic) }
            self?.refresh()
        }
    }

    func approveDraft(_ draft: AutomationSnapshot.DraftItem) {
        let file = homeDir.appendingPathComponent("drafts.json")
        if draft.channel == "mail" {
            var comps = URLComponents()
            comps.scheme = "mailto"
            comps.path = draft.to
            comps.queryItems = [
                URLQueryItem(name: "subject", value: draft.subject),
                URLQueryItem(name: "body", value: draft.body),
            ]
            if let url = comps.url { NSWorkspace.shared.open(url) }
        }
        work.async { [weak self] in
            guard let data = try? Data(contentsOf: file),
                  var list = try? JSONDecoder().decode([AutomationSnapshot.DraftItem].self, from: data) else { return }
            for i in list.indices where list[i].id == draft.id { list[i].status = "opened" }
            if let out = try? JSONEncoder().encode(list) { try? out.write(to: file, options: .atomic) }
            self?.refresh()
        }
    }

    func discardDraft(_ id: String) {
        let file = homeDir.appendingPathComponent("drafts.json")
        work.async { [weak self] in
            guard let data = try? Data(contentsOf: file),
                  var list = try? JSONDecoder().decode([AutomationSnapshot.DraftItem].self, from: data) else { return }
            for i in list.indices where list[i].id == id { list[i].status = "discarded" }
            if let out = try? JSONEncoder().encode(list) { try? out.write(to: file, options: .atomic) }
            self?.refresh()
        }
    }

    func deleteMacro(_ name: String) {
        let file = homeDir.appendingPathComponent("macros.json")
        work.async { [weak self] in
            guard let data = try? Data(contentsOf: file),
                  var list = try? JSONDecoder().decode([AutomationSnapshot.MacroItem].self, from: data) else { return }
            list.removeAll { $0.name == name }
            if let out = try? JSONEncoder().encode(list) { try? out.write(to: file, options: .atomic) }
            self?.refresh()
        }
    }

    func setPolicy(category: String, tier: String) {
        let dir = homeDir
        let file = dir.appendingPathComponent("autonomy.json")
        work.async { [weak self] in
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            var current = Self.defaultPolicy
            if let d = try? Data(contentsOf: file),
               let obj = try? JSONSerialization.jsonObject(with: d) as? [String: String] {
                for (k, v) in obj { current[k] = v }
            }
            current[category] = tier
            if let out = try? JSONSerialization.data(withJSONObject: current, options: [.prettyPrinted, .sortedKeys]) {
                FileManager.default.createFile(atPath: file.path, contents: out, attributes: [.posixPermissions: 0o600])
            }
            self?.refresh()
        }
    }

    private static let defaultPolicy: [String: String] = [
        "files_organize": "auto_allow",
        "browser_read": "auto_allow",
        "headless_browse": "auto_allow",
        "sandbox_readonly": "auto_allow",
        "sandbox_write": "batch_confirm",
        "draft_send": "always_ask",
        "mcp_mutating": "always_ask",
        "tool_forge": "batch_confirm",
        "council_run": "auto_allow",
    ]

    private static func load(from dir: URL) -> AutomationSnapshot {
        var snap = AutomationSnapshot()
        snap.policy = defaultPolicy
        if let d = try? Data(contentsOf: dir.appendingPathComponent("triggers.json")),
           let items = try? JSONDecoder().decode([AutomationSnapshot.TriggerItem].self, from: d) {
            snap.triggers = items
        }
        if let d = try? Data(contentsOf: dir.appendingPathComponent("drafts.json")),
           let items = try? JSONDecoder().decode([AutomationSnapshot.DraftItem].self, from: d) {
            snap.drafts = items
        }
        if let d = try? Data(contentsOf: dir.appendingPathComponent("macros.json")),
           let items = try? JSONDecoder().decode([AutomationSnapshot.MacroItem].self, from: d) {
            snap.macros = items
        }
        if let d = try? Data(contentsOf: dir.appendingPathComponent("skills_cache.json")),
           let items = try? JSONDecoder().decode([AutomationSnapshot.SkillItem].self, from: d) {
            snap.skills = items
        }
        if let d = try? Data(contentsOf: dir.appendingPathComponent("forged_tools/manifest.json")),
           let items = try? JSONDecoder().decode([AutomationSnapshot.ForgedToolItem].self, from: d) {
            snap.forgedTools = items
        }
        if let d = try? Data(contentsOf: dir.appendingPathComponent("improvement_traces.json")),
           let traces = try? JSONSerialization.jsonObject(with: d) as? [[String: Any]], !traces.isEmpty {
            let okCount = traces.filter { ($0["kind"] as? String) == "success" }.count
            snap.improveRatePct = (Double(okCount) / Double(traces.count)) * 100.0
        }
        if let d = try? Data(contentsOf: dir.appendingPathComponent("autonomy.json")),
           let pol = try? JSONSerialization.jsonObject(with: d) as? [String: String] {
            for (k, v) in pol { snap.policy[k] = v }
        }
        let runsDir = dir.appendingPathComponent("runs")
        if let files = try? FileManager.default.contentsOfDirectory(at: runsDir, includingPropertiesForKeys: [.contentModificationDateKey]) {
            for url in files where url.lastPathComponent.hasPrefix("dag_") && url.pathExtension == "json" {
                guard let d = try? Data(contentsOf: url),
                      let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
                      let id = obj["id"] as? String,
                      let goal = obj["goal"] as? String,
                      let nodes = obj["nodes"] as? [[String: Any]] else { continue }
                let done = nodes.filter { ($0["status"] as? String) == "done" }.count
                snap.plans.append(.init(id: id, goal: goal, status: (obj["status"] as? String) ?? "active", done: done, total: nodes.count))
            }
            for url in files where url.lastPathComponent.hasPrefix("council_") && url.pathExtension == "json" {
                guard let d = try? Data(contentsOf: url),
                      let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
                      let id = obj["id"] as? String,
                      let goal = obj["goal"] as? String else { continue }
                snap.councilRuns.append(.init(
                    id: id,
                    goal: goal,
                    status: (obj["status"] as? String) ?? "done",
                    verdict: (obj["skeptic_verdict"] as? String) ?? ""
                ))
            }
        }
        return snap
    }
}

struct AutomationsView: View {
    @ObservedObject var state: AppState
    @StateObject private var model = AutomationsModel()
    @ViewState private var approvingDraft: AutomationSnapshot.DraftItem?

    var body: some View {
        Form {
            Section(header: FormHeader("Triggers & Event Watchers")) {
                if model.snapshot.triggers.isEmpty {
                    Text("No active triggers yet. Ask Freefall to add a folder, interval, clipboard, or app trigger.")
                        .font(T.callout).foregroundStyle(P.ink2)
                } else {
                    ForEach(model.snapshot.triggers) { t in
                        HStack(spacing: 8) {
                            Toggle("", isOn: Binding(get: { t.enabled }, set: { model.toggleTrigger(t.id, enabled: $0) }))
                                .labelsHidden().toggleStyle(CanopySwitch())
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(t.kind.capitalized): \(t.target)").font(T.body)
                                Text(t.action).font(T.caption).foregroundStyle(P.ink2).lineLimit(1)
                            }
                            Spacer()
                            Button("Remove") { model.deleteTrigger(t.id) }.buttonStyle(LinkButton())
                        }
                    }
                }
            }
            Section(header: FormHeader("Checkpoint Task Plans (DAG)")) {
                if model.snapshot.plans.isEmpty {
                    Text("No multi-step DAG plans recorded yet.").font(T.callout).foregroundStyle(P.ink2)
                } else {
                    ForEach(model.snapshot.plans) { p in
                        LabeledContent(p.goal) {
                            Text("\(p.done)/\(p.total) · \(p.status)").font(T.mono).foregroundStyle(P.ink2)
                        }
                    }
                }
            }
            Section(header: FormHeader("Pending Drafts")) {
                let pending = model.snapshot.drafts.filter { $0.status == "pending_approval" }
                if pending.isEmpty {
                    Text("No drafts awaiting approval.").font(T.callout).foregroundStyle(P.ink2)
                } else {
                    ForEach(pending) { d in
                        HStack(spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(d.channel.capitalized) to \(d.to.isEmpty ? "recipient" : d.to): \(d.subject)").font(T.body)
                                Text(d.body).font(T.caption).foregroundStyle(P.ink2).lineLimit(2)
                            }
                            Spacer()
                            Button("Approve") { approvingDraft = d }.buttonStyle(SecondaryButton())
                            Button("Discard") { model.discardDraft(d.id) }.buttonStyle(LinkButton())
                        }
                    }
                }
            }
            Section(header: FormHeader("Superbrain Intelligence")) {
                LabeledContent("Compiled UI Skills") {
                    Text("\(model.snapshot.skills.count)").font(T.mono).foregroundStyle(P.ink2)
                }
                LabeledContent("Self-Tested Forged Tools") {
                    Text("\(model.snapshot.forgedTools.count)").font(T.mono).foregroundStyle(P.ink2)
                }
                LabeledContent("Research Council Runs") {
                    Text("\(model.snapshot.councilRuns.count)").font(T.mono).foregroundStyle(P.ink2)
                }
                LabeledContent("Self-Improvement Reliability") {
                    Text(String(format: "%.1f%%", model.snapshot.improveRatePct)).font(T.mono).foregroundStyle(P.ink2)
                }
                if !model.snapshot.councilRuns.isEmpty {
                    ForEach(model.snapshot.councilRuns.prefix(3)) { c in
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Council: \(c.goal)").font(T.body).lineLimit(1)
                            if !c.verdict.isEmpty {
                                Text(c.verdict).font(T.caption).foregroundStyle(P.ink2).lineLimit(2)
                            }
                        }
                    }
                }
            }
            Section(header: FormHeader("Saved Semantic Macros")) {
                if model.snapshot.macros.isEmpty {
                    Text("No saved macros yet.").font(T.callout).foregroundStyle(P.ink2)
                } else {
                    ForEach(model.snapshot.macros) { m in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(m.name).font(T.body)
                                Text("\(m.steps.count) steps").font(T.caption).foregroundStyle(P.ink2)
                            }
                            Spacer()
                            Button("Delete") { model.deleteMacro(m.name) }.buttonStyle(LinkButton())
                        }
                    }
                }
            }
            Section(header: FormHeader("Autonomy Policy")) {
                ForEach(AutomationsModel.policyCategories, id: \.key) { item in
                    Picker(item.label, selection: Binding(
                        get: { model.snapshot.policy[item.key] ?? "batch_confirm" },
                        set: { model.setPolicy(category: item.key, tier: $0) }
                    )) {
                        Text("Auto-run").tag("auto_allow")
                        Text("Ask / batch").tag("batch_confirm")
                        Text("Always ask").tag("always_ask")
                    }
                }
            }
            Section(header: FormHeader("Controls & Recovery")) {
                HStack(spacing: 12) {
                    Button("Refresh") { model.refresh() }
                    Button("Force Restart Freefall") { Watchdog.forceRestart() }
                }
                Text("Tip: Press Ctrl+Opt+Cmd+Esc anytime to force-restart Freefall even if another dialog freezes.")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
        .formStyle(.grouped)
        .frame(width: 680, height: 520)
        .onAppear { model.refresh() }
        .confirmationDialog(
            "Open draft to \(approvingDraft?.to.isEmpty == false ? approvingDraft!.to : "recipient")?",
            isPresented: Binding(get: { approvingDraft != nil }, set: { if !$0 { approvingDraft = nil } }),
            titleVisibility: .visible
        ) {
            Button("Open in Mail") {
                if let d = approvingDraft { model.approveDraft(d) }
                approvingDraft = nil
            }
            Button("Cancel", role: .cancel) { approvingDraft = nil }
        }
    }
}
