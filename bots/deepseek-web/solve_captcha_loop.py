import subprocess
import time
import cv2
import numpy as np

def run(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)

def get_screen():
    run("DISPLAY=:0 import -window root /tmp/screen_current.png")
    return cv2.imread("/tmp/screen_current.png")

def click(x, y):
    run(f"DISPLAY=:0 xdotool mousemove {x} {y} click 1")
    time.sleep(0.3)

def detect_vacant(card):
    # Spots in card coordinates
    spots = [
        ('R1_S1', 370, 600),
        ('R1_S2', 540, 600),
        ('R1_S3', 720, 600),
        ('R2_S1', 380, 880),
        ('R2_S2', 550, 880),
        ('R2_S3', 730, 880)
    ]
    vacant = []
    for name, x, y in spots:
        patch = card[y-30:y+30, x-30:x+30]
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        sat = np.mean(hsv[:, :, 1])
        val_std = np.std(hsv[:, :, 2])
        is_car = (sat > 15) or (val_std > 20)
        print(f"  Spot {name}: sat={sat:.1f}, val_std={val_std:.1f} -> {'Car' if is_car else 'VACANT'}")
        if not is_car:
            vacant.append((name, x, y))
    return vacant

def main():
    print("=== Step 1: Ensure Chrome Active ===")
    run("DISPLAY=:0 xdotool search --onlyvisible --class google-chrome windowactivate windowraise windowfocus")
    time.sleep(0.5)

    tpl_v = cv2.imread("/tmp/tpl_vacant.png")

    # Step 2: Check screen
    screen = get_screen()
    print(f"Screen size: {screen.shape}")

    # Check if Google login button visible (X: 1450, Y: 1430)
    print("Clicking '使用 Google 账号登录'...")
    click(1450, 1430)
    time.sleep(1.2)

    for attempt in range(15):
        screen = get_screen()
        # Card region: Y: 550:1750, X: 1100:2200
        card = screen[550:1750, 1100:2200]
        
        # Check if card is present: top teal header exists
        # Header is teal: BGR approx [150, 130, 0]
        teal_mask = (card[40:150, 50:500, 0] > 100) & (card[40:150, 50:500, 1] > 90) & (card[40:150, 50:500, 2] < 50)
        has_card = np.sum(teal_mask) > 1000
        
        if not has_card:
            print(f"[{attempt}] No captcha card on screen! Checking if logged in or redirected...")
            # Check URL or window state
            break

        print(f"[{attempt}] Captcha card detected!")
        # Check if vacant
        res_v = cv2.matchTemplate(card, tpl_v, cv2.TM_CCOEFF_NORMED).max()
        print(f"  Match vacant: {res_v:.3f}")

        if res_v > 0.85:
            print("  -> Solvable Vacant Parking Challenge!")
            vacant_spots = detect_vacant(card)
            print(f"  Found {len(vacant_spots)} vacant spots: {[s[0] for s in vacant_spots]}")
            for name, x, y in vacant_spots:
                screen_x = 1100 + x
                screen_y = 550 + y
                print(f"  Clicking {name} at ({screen_x}, {screen_y})...")
                click(screen_x, screen_y)
                time.sleep(0.3)
            # Click Next / Verify button (2060, 1650)
            print("  Clicking Next / Verify button (2060, 1650)...")
            click(2060, 1650)
            time.sleep(1.5)
        else:
            print("  -> Different challenge, clicking refresh (1300, 1660)...")
            click(1300, 1660)
            time.sleep(1.5)

    print("=== Captcha loop finished. Taking final screen ===")
    final_screen = get_screen()
    cv2.imwrite("/tmp/final_login_screen.png", final_screen)
    print("Done!")

if __name__ == "__main__":
    main()
