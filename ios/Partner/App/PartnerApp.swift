import SwiftUI
import UIKit
import UserNotifications

@main
struct PartnerApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var store = AppStore()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(store)
                .tint(Brand.accent)
                .onAppear { appDelegate.store = store }
        }
    }
}

/// Push notifications (see AppStore+Server.swift, "Push notifications"): receives this phone's APNs token,
/// decides whether a push shows while the app is open, and opens the right screen when one is tapped.
final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    weak var store: AppStore?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let token = deviceToken.map { String(format: "%02x", $0) }.joined()
        Task { @MainActor in self.store?.didReceivePushToken(token) }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        print("Push registration failed: \(error.localizedDescription)")
    }

    /// While the app is open: show it, unless it's a message in the chat you're looking at.
    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        let push = PushInfo(notification.request.content.userInfo)
        let show = await MainActor.run { self.store?.pushArrivedWhileOpen(push) ?? true }
        return show ? [.banner, .list, .sound] : []
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let push = PushInfo(response.notification.request.content.userInfo)
        await MainActor.run { self.store?.openFromPush(push) }
    }
}

/// What the server puts next to the alert (backend/services/push_service.py).
struct PushInfo: Sendable {
    enum Kind: String, Sendable { case message, event }
    let kind: Kind?
    let eventID: String?

    init(_ userInfo: [AnyHashable: Any]) {
        kind = (userInfo["type"] as? String).flatMap(Kind.init(rawValue:))
        eventID = userInfo["event_id"] as? String
    }
}

enum AppTab: Hashable {
    case discover, explore, create, chats, plans
}

struct RootView: View {
    @Environment(\.scenePhase) private var scenePhase
    @Environment(AppStore.self) private var store

    var body: some View {
        ZStack(alignment: .top) {
            if !store.canOpenApp {
                SignInView()
                    .transition(.opacity)
            } else if store.hasOnboarded {
                MainTabView()
                    .transition(.opacity.combined(with: .scale(scale: 1.02)))
            } else {
                OnboardingView()
                    .transition(.opacity)
            }

            if let banner = store.banner {
                BannerView(banner: banner)
                    .transition(.move(edge: .top).combined(with: .opacity))
                    .onTapGesture { withAnimation(.smooth) { store.banner = nil } }
                    .zIndex(10)
                    .padding(.top, 4)
            }
        }
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            // Opening the app (or coming back to it) after a plan you joined: ask how it went.
            store.checkForAttendancePrompts()
            while !Task.isCancelled {
                store.publishScheduledPosts()
                do {
                    try await Task.sleep(for: .seconds(1))
                } catch {
                    return
                }
            }
        }
        .task(id: store.hasOnboarded && store.auth.isSignedIn && scenePhase == .active) {
            // Pull shared events from the backend while the app is open.
            guard store.hasOnboarded, store.auth.isSignedIn, scenePhase == .active else { return }
            while !Task.isCancelled {
                await store.syncWithServer()
                try? await Task.sleep(for: .seconds(15))
            }
        }
        .animation(.smooth(duration: 0.5), value: store.hasOnboarded)
        .animation(.smooth(duration: 0.5), value: store.canOpenApp)
        .sensoryFeedback(.success, trigger: store.banner?.id) { _, new in new != nil }
    }
}

struct MainTabView: View {
    @Environment(AppStore.self) private var store
    @State private var hostTabSelected = false
    /// The plan the attendance popup was showing, for its onDismiss (by then the item is nil).
    @State private var attendanceShown: Activity?

    var body: some View {
        @Bindable var store = store
        // Keep the last content tab so dismissing Host returns to it.
        let selection = Binding<AppTab>(
            get: { hostTabSelected ? .create : store.selectedTab },
            set: { tab in
                if tab == .create {
                    hostTabSelected = true
                    store.showCreate = true
                } else {
                    hostTabSelected = false
                    store.selectedTab = tab
                }
            }
        )
        TabView(selection: selection) {
            Tab("Explore", systemImage: "map.fill", value: AppTab.explore) {
                ExploreView()
            }
            Tab("Discover", systemImage: "sparkles.rectangle.stack.fill", value: AppTab.discover) {
                DiscoverView()
            }
            Tab("Host", systemImage: "plus.circle.fill", value: AppTab.create) {
                Color.clear
            }
            Tab("Chats", systemImage: "bubble.left.and.bubble.right.fill", value: AppTab.chats) {
                ChatsView()
            }
            .badge(store.totalUnread)
            Tab("Plans", systemImage: "calendar", value: AppTab.plans) {
                PlansView()
            }
            .badge(store.requests.count)
        }
        .tabBarMinimizeBehavior(.onScrollDown)
        .overlay {
            // First run (or a replay from Profile): show how swiping works over Discover.
            if store.showsSwipeTutorial && store.selectedTab == .discover && !store.showCreate
                && !store.showProfile && !store.showPlanner {
                SwipeTutorialView {
                    withAnimation(.smooth(duration: 0.35)) { store.finishSwipeTutorial() }
                }
                .transition(.opacity)
            }
        }
        .animation(.smooth(duration: 0.35), value: store.showsSwipeTutorial)
        .sheet(isPresented: $store.showCreate, onDismiss: {
            hostTabSelected = false
        }) {
            CreateActivityView()
        }
        .sheet(isPresented: $store.showPlanner) { PlannerView(initialQuery: store.debugPlannerQuery) }
        .sheet(isPresented: $store.showProfile) { ProfileView() }
        // Tapping a "new event" push opens that event.
        .sheet(item: $store.requestedActivity) { activity in
            NavigationStack { ActivityDetailView(activity: activity, isSheet: true) }
        }
        // After a plan you joined: "Did you attend?", one plan at a time.
        .sheet(item: $store.attendancePrompt, onDismiss: {
            if let plan = attendanceShown { store.finishAttendancePrompt(plan) }
            attendanceShown = nil
        }) { plan in
            AttendancePromptView(activity: plan)
                .onAppear { attendanceShown = plan }
        }
        .onChange(of: store.showsSwipeTutorial) { _, showing in
            if !showing { store.checkForAttendancePrompts() }
        }
    }
}
