const { ethers, network } = require("hardhat");
const fs   = require("fs");
const path = require("path");

async function main() {
  const [deployer] = await ethers.getSigners();
  const oracle = deployer;
  const admin = deployer;

  console.log("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━");
  console.log("  LendChain — Deploy");
  console.log("  Network :", network.name);
  console.log("  Deployer:", deployer.address);
  console.log("  Balance :", ethers.formatEther(await ethers.provider.getBalance(deployer.address)), "ETH");
  console.log("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━");

  // 1. Deploy KYCRegistry
  console.log("\n[1/4] Deploying KYCRegistry...");
  const KYC = await ethers.getContractFactory("KYCRegistry");
  const kyc = await KYC.deploy();
  await kyc.waitForDeployment();
  console.log("      ✅", kyc.target);

  // 2. Deploy LendChain
  console.log("[2/4] Deploying LendChain...");
  const LC = await ethers.getContractFactory("LendChain");
  const lc = await LC.deploy(oracle.address, kyc.target);
  await lc.waitForDeployment();
  console.log("      ✅", lc.target);

  // 3. Add admin to KYCRegistry
  console.log("[3/4] Configuring roles...");
  await kyc.addAdmin(admin.address);
  console.log("      Admin added:", admin.address);

  // 4. Seed LendChain with ETH for disbursements (local only)
  if (network.name === "localhost" || network.name === "hardhat") {
    const seed = ethers.parseEther("50");
    await deployer.sendTransaction({ to: lc.target, value: seed });
    console.log("      Seeded LendChain with 50 ETH");
  }

  // ── Export addresses + ABIs to frontend/src/contracts/ ──
  console.log("\n[4/4] Exporting ABIs and addresses...");
  const outDir = path.join(__dirname, "../../frontend/src/contracts");
  fs.mkdirSync(outDir, { recursive: true });

  const deployment = {
    network:     network.name,
    chainId:     network.config.chainId ?? 31337,
    deployedAt:  new Date().toISOString(),
    deployer:    deployer.address,
    oracle:      oracle.address,
    admin:       admin.address,
    KYCRegistry: kyc.target,
    LendChain:   lc.target,
  };

  // Write deployment.json
  fs.writeFileSync(
    path.join(outDir, "deployment.json"),
    JSON.stringify(deployment, null, 2)
  );

  // Extract and write ABIs
  const kycArtifact = await hre.artifacts.readArtifact("KYCRegistry");
  const lcArtifact  = await hre.artifacts.readArtifact("LendChain");

  fs.writeFileSync(
    path.join(outDir, "KYCRegistry.abi.json"),
    JSON.stringify(kycArtifact.abi, null, 2)
  );
  fs.writeFileSync(
    path.join(outDir, "LendChain.abi.json"),
    JSON.stringify(lcArtifact.abi, null, 2)
  );

  // Also write to backend
  const backendOut = path.join(__dirname, "../../backend/contracts");
  fs.mkdirSync(backendOut, { recursive: true });
  fs.writeFileSync(path.join(backendOut, "deployment.json"), JSON.stringify(deployment, null, 2));
  fs.writeFileSync(path.join(backendOut, "KYCRegistry.abi.json"), JSON.stringify(kycArtifact.abi, null, 2));
  fs.writeFileSync(path.join(backendOut, "LendChain.abi.json"), JSON.stringify(lcArtifact.abi, null, 2));

  console.log("      ABIs → frontend/src/contracts/");
  console.log("      ABIs → backend/contracts/");

  console.log("\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━");
  console.log("  ✅ Deployment complete!");
  console.log("  KYCRegistry:", kyc.target);
  console.log("  LendChain:  ", lc.target);
  console.log("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━");
}

main().catch(e => { console.error(e); process.exitCode = 1; });
