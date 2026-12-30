# Scrabble Tournament Rules

General rules for data structures and operations related to a Scrabble tournament (WESPA)

# Games

 - Each game is played by two players. 
 - The final score is two numeric values, e.g., 407-350. 
 - Scores can be negative. 
 - The higher scoring player gets one point (win) in the standings
 - Draws are possible. A draw counts as a half point (win) in the standings
 - Tiebreak for players on identical wins is overall cumulative margin (spread)

# Byes and Forfeits

 - There are two types of nonrated results: Bye, and Forfeit
 - A bye is counted as a win in tournament results. A bye can come with cumulative spread determined by the tournament director (TD)
 - A forfeit is counted as a loss in tournament results. A forfeit can come with a loss of spread determined by the director.
 - If a round is paired, and a player is a no-show, the present player is awarded a bye and the missing player is awarded a forfeit. 
 - A player may withdraw from a tournament (e.g., due to illness) and they are removed from the pairings and not awarded a bye or a forfeit. 
 - A withdrawn player may later reenter the tournament.
 - It is possible to make up missed games (due to no-show or withdrawl) out of order. For example, Player A is delayed to arrive and misses round 1 vs Player B. Player A and B may play during a lunch break after Round 4, and have results for Round 1 entered after Round 4.

# wespa 0.1 Scoring and Standings

 - An actual game win scores 1 point, a draw 0.5 points, and a loss 0 points. Spread is
   the winner's score minus the opponent's score (or zero for a draw) and is applied with
   opposite signs to the two players.
 - A bye scores 1 point plus the player's recorded signed bye spread. A forfeit scores
   0 points plus the player's recorded signed forfeit spread. On a board bye/forfeit pair,
   the present player receives the bye and the absent player receives the forfeit.
 - Byes and forfeits are tracked separately from actual game wins, draws, and losses.
   Actual games played counts only wins, draws, and losses; byes and forfeits are not
   rated games.
 - Standings are computed per division and include every player in the division,
   including withdrawn players and players with no outcomes. Draft rounds and unresolved
   boards contribute nothing; recorded outcomes in started or completed rounds count
   immediately.
 - Sort order is total points descending, then cumulative spread descending, then
   division display number ascending, then stable player ID. Players equal on both points
   and spread share a rank under standard competition ranking (1, 2, 2, 4); the display
   number and player ID only fix display order.

