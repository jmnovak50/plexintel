import { BrowserRouter, Routes, Route } from "react-router-dom";
import { ThemeProvider } from "./context/ThemeContext";
import { TimeZoneProvider } from "./context/TimeZoneContext";
import Login from "./pages/Login";
import Welcome from "./pages/Welcome";
import PostLogin from "./pages/PostLogin";
import Admin from "./pages/Admin";
import AdminSettings from "./pages/AdminSettings";
import AdminDigest from "./pages/AdminDigest";
import AdminDimensions from "./pages/AdminDimensions";
import AdminPipeline from "./pages/AdminPipeline";
import AdminDiscovery from "./pages/AdminDiscovery";
import AdminEligibility from "./pages/AdminEligibility";
import ContentLifecycleFoundation from "./pages/ContentLifecycleFoundation";
import DigestUnsubscribe from "./pages/DigestUnsubscribe";
import Recommendations from "./components/Recommendations";

function App() {
  return (
    <ThemeProvider>
      <BrowserRouter>
        <TimeZoneProvider>
          <Routes>
            <Route path="/" element={<Login />} />
            <Route path="/welcome" element={<Welcome />} />
            <Route path="/post-login" element={<PostLogin />} />
            <Route path="/recs" element={<Recommendations />} />
            <Route path="/admin" element={<Admin />} />
            <Route path="/admin/settings" element={<AdminSettings />} />
            <Route path="/admin/digest" element={<AdminDigest />} />
            <Route path="/admin/dimensions" element={<AdminDimensions />} />
            <Route path="/admin/pipeline" element={<AdminPipeline />} />
            <Route path="/admin/discovery" element={<AdminDiscovery />} />
            <Route path="/admin/eligibility" element={<AdminEligibility />} />
            <Route path="/admin/engagement" element={<ContentLifecycleFoundation stage="engagement" />} />
            <Route path="/admin/requests" element={<ContentLifecycleFoundation stage="requests" />} />
            <Route path="/requests" element={<ContentLifecycleFoundation stage="queue" />} />
            <Route path="/digest/unsubscribe/:token" element={<DigestUnsubscribe />} />
          </Routes>
        </TimeZoneProvider>
      </BrowserRouter>
    </ThemeProvider>
  );
}

export default App;
