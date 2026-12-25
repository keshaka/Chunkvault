import { DriveRack } from "./DriveRack";
import { SignInButton } from "./SignIn";

export function NoAccounts() {
  return (
    <section className="hero start">
      <div className="hero-text">
        <h1>No accounts connected yet</h1>
        <p className="muted">
          chunkvault keeps your files in your own Google Drives. Connect at least two to keep two
          copies of each file.
        </p>
        <SignInButton primary />
      </div>
      <div className="hero-drives">
        <DriveRack />
      </div>
    </section>
  );
}
