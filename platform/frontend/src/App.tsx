import StackHistory from "./components/StackHistory";
import { lazy, Suspense } from "react";
import { Link, Navigate, NavLink, Route, Routes, useLocation, useParams } from "react-router-dom";
import { getToken, isGuest, setToken } from "./lib/api";
import LoginPage from "./pages/LoginPage";
import GalleryPage from "./pages/GalleryPage";
import ProjectPage from "./pages/ProjectPage";

const WorkspacePage = lazy(() => import("./pages/WorkspacePage"));
const JobsPage = lazy(() => import("./pages/JobsPage"));
const HelpPage = lazy(() => import("./pages/HelpPage"));
const CascadePage = lazy(() => import("./pages/CascadePage"));
const BoxTilesPage = lazy(() => import("./pages/BoxTilesPage"));
const MorphologyPage = lazy(() => import("./pages/MorphologyPage"));
const TrainPage = lazy(() => import("./pages/TrainPage"));
const ModelsPage = lazy(() => import("./pages/ModelsPage"));
const InstanceStackPage = lazy(() => import("./pages/InstanceStackPage"));

function InstanceRedirect() {
  const { projectId } = useParams();
  return <Navigate to={`/projects/${projectId}`} replace />;
}

function CascadeRoute() {
  const { stackId } = useParams();
  return <CascadePage key={stackId} />;
}

function BoxRoute() {
  const { stackId } = useParams();
  return <BoxTilesPage key={stackId} />;
}

function Shell({ children }: { children: React.ReactNode }) {
  const authed = !!getToken();
  const { stackId } = useParams();
  const { pathname } = useLocation();
  // Box tiles use in-tile undo/redo; hide stack Save / Version history so Ctrl+Z is not stolen.
  const showStackHistory = !!stackId && !pathname.includes("/boxes");
  return (
    <div className={isGuest() ? "app-shell guest-session" : "app-shell"}>
      <header className="topbar">
        <Link to="/" className="brand">
          PixCell
        </Link>
        {authed && (
          <>
            <NavLink to="/" end>
              Projects
            </NavLink>
            <NavLink to="/models">Models</NavLink>
            <NavLink to="/help">Help</NavLink>
            {isGuest() && <Link to="/login">Guest · Create account</Link>}
            <button
              onClick={() => {
                setToken(null);
                window.location.href = "/login";
              }}
            >
              Log out
            </button>
          </>
        )}
      </header>
      {showStackHistory && stackId && (
        <StackHistory
          key={stackId}
          stackId={stackId}
          compact={/^\/projects\/[^/]+\/stacks\/[^/]+$/.test(pathname)}
        />
      )}
      <div className="shell-main">{children}</div>
    </div>
  );
}

function Private({ children }: { children: React.ReactNode }) {
  const { pathname, search, hash } = useLocation();
  if (!getToken()) return <Navigate to="/login" replace state={{ returnTo: pathname + search + hash }} />;
  return <Shell>{children}</Shell>;
}

export default function App() {
  return (
    <Suspense
      fallback={
        <p role="status" className="help">
          Loading workspace…
        </p>
      }
    >
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/"
          element={
            <Private>
              <GalleryPage />
            </Private>
          }
        />
        <Route
          path="/models"
          element={
            <Private>
              <ModelsPage />
            </Private>
          }
        />
        <Route
          path="/projects/:projectId"
          element={
            <Private>
              <ProjectPage />
            </Private>
          }
        />
        <Route
          path="/projects/:projectId/instances"
          element={
            <Private>
              <InstanceRedirect />
            </Private>
          }
        />
        <Route
          path="/projects/:projectId/stacks/:stackId"
          element={
            <Private>
              <InstanceStackPage />
            </Private>
          }
        />
        <Route
          path="/projects/:projectId/morphology"
          element={
            <Private>
              <MorphologyPage />
            </Private>
          }
        />
        <Route
          path="/projects/:projectId/train"
          element={
            <Private>
              <TrainPage />
            </Private>
          }
        />
        <Route
          path="/projects/:projectId/jobs"
          element={
            <Private>
              <JobsPage />
            </Private>
          }
        />
        <Route
          path="/stacks/:stackId/boxes"
          element={
            <Private>
              <BoxRoute />
            </Private>
          }
        />
        <Route
          path="/stacks/:stackId/cascade"
          element={
            <Private>
              <CascadeRoute />
            </Private>
          }
        />
        <Route
          path="/stacks/:stackId"
          element={
            <Private>
              <WorkspacePage />
            </Private>
          }
        />
        <Route
          path="/help"
          element={
            <Private>
              <HelpPage />
            </Private>
          }
        />
      </Routes>
    </Suspense>
  );
}
